# nutrition-diary-and-targets Specification

## Purpose

Describe the athlete's local nutrition diary, nutrient completeness, expenditure comparisons, and body-history presentation. Re-validated against application revision `d1beefd77`. Evidence below is source/test inspection unless execution is recorded separately. The inspected nutrition flow has no saved calorie/macro target or adaptive-target calculation; its running-day expenditure projection is not a target. Food definitions belong to `food-catalog-and-meal-library`, external writes to `nutrition-provider-sync`, and loading to `view-refresh-and-client-state`.

## Requirements

### Requirement: Protected diary reads and explicit local mutations
The system SHALL expose day and history reads only to an authenticated athlete and process nutrition mutations through the authenticated, CSRF-protected API boundary.

#### Scenario: Read a selected day
- **WHEN** an authenticated athlete requests a valid diary date
- **THEN** the response contains that date's local entries, counts, totals, and expenditure metadata; an omitted date uses the athlete-local day.

#### Scenario: Reject unauthenticated reads
- **WHEN** an unauthenticated caller requests nutrition history
- **THEN** authentication fails before accessing the nutrition service.

#### Scenario: Reject an unauthorized mutation
- **WHEN** a nutrition POST or PUT lacks the required session or CSRF proof
- **THEN** the shared HTTP boundary rejects it before dispatching a durable nutrition mutation.

Evidence: `backend/http_api/nutrition.py::NutritionGetRoutes.routes`, `backend/http_api/handler.py::RequestHandler._post`; `tests/test_server_http.py::ServerHttpTests.test_every_table_route_checks_access_before_its_handler_runs`. Mutation protection also uses the shared HTTP authentication contract; these route-unit tests do not exercise a real browser session.

### Requirement: Validated local entries with trustworthy provenance
The system SHALL validate diary entry data before persistence, retain an entry identity and source provenance, and derive nutrition provenance from the accepted input path rather than trusting a supplied provenance object.

#### Scenario: Record a manual entry
- **WHEN** the athlete submits a description, valid date, finite calories from 0 through 10000, and optional finite macros from 0 through 1000 grams
- **THEN** the entry is persisted locally with normalized calories/macros, source, and an identifier and can be read again.

#### Scenario: Reject invalid entry data
- **WHEN** required calories or description are missing, a date or meal type is invalid, or a nutrient is negative, nonfinite, or out of range
- **THEN** validation fails without saving the invalid entry.

#### Scenario: Distinguish estimates and authoritative food calculations
- **WHEN** an entry uses Coach/photo/voice estimates, packaging values, or database/product components
- **THEN** its basis identifies the accepted estimate, label, or frozen server calculation; a client-supplied basis does not establish database provenance.

Evidence: `backend/nutrition/models.py::normalize_nutrition_entry`, `backend/nutrition/meal_library.py::NutritionMealLibraryService.prepare_values`, `backend/nutrition/diary.py::NutritionDiaryService.log_meal`; `tests/test_nutrition.py::NutritionRepositoryAndServiceTests.test_log_and_get_meal`, `tests/test_nutrition_composition.py::NutritionCompositionTests.test_composite_rejects_forged_authoritative_values_and_unknown_macros_propagate`. See `food-catalog-and-meal-library` for component validation.

### Requirement: Athlete-local dates and explicit time knowledge
The system SHALL preserve the selected consumption date and distinguish a known meal time from an unknown time. Unknown time SHALL require an explicit meal type and use a neutral ordering anchor without presenting it as an observed time.

#### Scenario: Default at local midnight
- **WHEN** an entry omits the date after midnight in the athlete's configured timezone
- **THEN** the entry uses the athlete-local date, even if UTC is still the previous day.

#### Scenario: Log without a known time
- **WHEN** an entry declares `logged_time_known=false` and an explicit breakfast, lunch, dinner, or snack type
- **THEN** that type is retained, the stored ordering anchor is noon on the meal date, and the UI omits a clock-time claim.

#### Scenario: Correct a previously unknown time
- **WHEN** a correction explicitly supplies a meal time without overriding the time-knowledge flag
- **THEN** the entry becomes known-time and the supplied time is combined with its meal date.

Evidence: `backend/nutrition/models.py::_normalize_logged_time`, `backend/nutrition/diary.py::_names_time_without_flag`, `public/nutrition.js::nutritionCard`; `tests/test_nutrition.py::NutritionRepositoryAndServiceTests.test_meal_logged_after_athlete_local_midnight_uses_athlete_local_day`, `tests/test_nutrition_meal_times.py::NutritionMealTimeTests.test_unknown_time_keeps_explicit_meal_type_and_noon_anchor`, `tests/test_nutrition_meal_times.py::NutritionMealTimeTests.test_naming_a_time_makes_an_unknown_time_known`.

### Requirement: Targeted corrections and deletion
The system SHALL update or delete the identified local meal, and preserve omitted correction fields. Nothing is marked for an export, as nutrition is never sent to a provider. Invalid or missing targets SHALL produce an error.

#### Scenario: Move and correct a meal
- **WHEN** the athlete corrects calories and the meal date of an existing entry
- **THEN** its identity, source, and other omitted fields remain, and the meal sits on its new date.

#### Scenario: Add a product to a logged meal
- **WHEN** the athlete adds a saved product to a logged meal
- **THEN** the change gets a change-history record, so it can be undone.

#### Scenario: Invalid correction
- **WHEN** a correction is empty, contains unsupported fields or invalid nutrient values, or names a nonexistent entry
- **THEN** the service rejects it and retains the valid local state.

#### Scenario: No direct entry update route
- **WHEN** a client sends `PUT /api/nutrition/entry`
- **THEN** no nutrition route handles it and no entry changes; an entry is corrected only through the Coach correction with its field whitelist, `manual_correction` basis and undo reference, or through the component edit.

Evidence: `backend/http_api/nutrition.py::NutritionPutRoutes.routes`, `backend/nutrition/diary.py::NutritionDiaryService.correct_meal`, `backend/nutrition/diary.py::NutritionDiaryService.delete_meal`, `backend/nutrition/diary.py::NutritionDiaryService.add_product_to_meal`; `tests/test_nutrition_api_and_sync.py::NutritionHttpApiTests.test_put_entry_route_is_removed`, `tests/test_nutrition_history.py::NutritionHistoryTests.test_undo_of_an_added_product_restores_the_previous_meal`, `tests/test_nutrition.py::NutritionRepositoryAndServiceTests.test_correct_meal_preserves_omitted_fields_and_moves_the_day`, `tests/test_nutrition.py::NutritionRepositoryAndServiceTests.test_correct_meal_rejects_empty_invalid_or_missing_target`. Shared history/undo authorization is owned by the history and Coach contracts.

### Requirement: Saved meals and composed meals are managed in the UI
The system SHALL let the athlete in Ernährung › Produkte list the saved meals, log one for a number of portions on a day, rename it, delete it, compose a meal of several foods with amounts and keep or log it, and save a diary meal as a saved meal, each through the use cases of the Coach tools, with the server calculating every value and a receipt with undo.

#### Scenario: Saved meal routes
- **WHEN** the athlete lists, creates, renames, deletes or logs a saved meal, or saves a diary meal as one
- **THEN** `GET /api/nutrition/templates`, `POST /api/nutrition/templates`, `POST /api/nutrition/templates/delete` (`confirmed: true`), `POST /api/nutrition/templates/log` and `POST /api/nutrition/templates/from-entry` answer; the client sends names, amounts, ids, day, time and type, never nutrient values, a saved meal change never changes logged entries, and the response carries the undo reference

#### Scenario: Composed meal
- **WHEN** the athlete composes a meal from foods and amounts
- **THEN** it is logged with `POST /api/nutrition/entry` (`components`) or kept with `POST /api/nutrition/templates` (`components`), calculated by the server

#### Scenario: An estimate in a composed meal
- **WHEN** the athlete presses "Schätzung hinzufügen" in "Mahlzeit zusammenstellen" and enters a name, kcal, carbohydrates, protein and fat (the macros may stay empty) with or without "Mengen nur geschätzt"
- **THEN** the dialog lists it as one portion with the chip "Schätzung" and sends it as an `estimate` component (the only component whose nutrient values the client states, validated by the same server rule as the MCP tool `save_nutrition_entry`); with "Mengen nur geschätzt" the logged entry carries `estimate_uncertain`, and receipt and undo are those of any logged meal (#4610)

#### Scenario: A pot of a batch recipe
- **WHEN** the athlete enters "Gekocht gewogen, ganzer Topf (g)" in "Mahlzeit zusammenstellen" and keeps the meal
- **THEN** the button reads "Als Topf speichern", "Eintragen" is not offered, and `cooked_weight_g` is sent with the components; the saved meal's card reads "Topf · 1.850 g gekocht · 3.330 kcal" and "pro 100 g: …"; "Eintragen" asks for "Menge (g)" with the chips "Anteil vom Topf" (¼, ⅓, ½, Alles, each filling its grams, kept only while the grams equal its amount) and the values of the entered grams, and sends `cooked_g`, never portions; the pencil dialog edits the cooked weight, and the one-tap list of "+ Mahlzeit" opens that dialog for a pot (#4916)

#### Scenario: A meal added from the diary
- **WHEN** the athlete presses "+ Mahlzeit" under a diary day that is not in the future
- **THEN** a sheet offers the meal types Frühstück, Mittagessen, Abendessen and Snack, the product and food search and the saved meals; a picked product or food asks for its amount in its own unit and is logged on the shown day through the meal create path (a product also through its offline outbox), and a saved meal is logged with `POST /api/nutrition/templates/log` (#4304)

#### Scenario: A relog queued before the frequent-meals row went still replays (#4915, #5074)
- **WHEN** an offline outbox holds a `POST /api/nutrition/entry/relog` with `id` or `from_date` from the removed row (the diary shows no frequent-meals row and `GET /api/nutrition/frequent` is gone)
- **THEN** the replay copies the stored entries with their nutrient basis and estimate flag onto the named day as new entries without recalculating, once per `Idempotency-Key`

Evidence: `backend/http_api/nutrition.py::NutritionPostRoutes._save_template`, `backend/nutrition/meal_library.py::NutritionMealLibraryService.save_template_from_meal`, `public/nutrition-templates.js`; `tests/nutrition-meal-compose.test.cjs`, `tests/test_nutrition_composition.py::NutritionCompositionTests::test_saved_meal_routes_keep_log_and_delete_with_the_server_values`, `tests/test_nutrition_uncertain_flag.py::UncertainMealFlagTests::test_the_compose_dialog_logs_an_estimate_component_like_the_mcp_tool`, `e2e/saved-meals.spec.js`, `backend/nutrition/frequent_meals.py::FrequentMealsService.relog`, `backend/http_api/nutrition_relog.py`, `tests/test_frequent_meals.py`, `tests/test_idempotency.py`.

### Requirement: A logged meal's components are edited directly
The system SHALL let the athlete remove a component of a logged meal, change its amount, or swap it for another database food or saved product, addressed by position, or add one as a new component (#4270). The server SHALL scale the stored snapshot or calculate from the food or product ID and the amount; a client SHALL send no nutrient values. The meal keeps its source, becomes a composite, gets a change-history record and has its date marked pending; templates stay unchanged.

#### Scenario: Change an amount
- **WHEN** the athlete sets a component to a new amount
- **THEN** its nutrients scale with the amount from its stored origin, the other components stay as stored, and the meal totals follow.

#### Scenario: The description follows the components
- **WHEN** components change and the description starts with an amount in g, ml, portions or packages (a component list the Coach wrote), also by a Coach correction of the components that names no description
- **THEN** it is rebuilt as "<amount> <name>, ..." from the stored component names (#4969); any other name, or a description the correction names, stays, and undo restores it with the components.

#### Scenario: Swap a component
- **WHEN** the athlete swaps a component for another food or product
- **THEN** its amount and unit stay and its nutrients and origin come from the new food; a food counted in another unit fails with `food_unit_mismatch` and nothing changes.

#### Scenario: Add a component
- **WHEN** the athlete adds a database food or saved product with its amount in its own unit
- **THEN** it is appended with its calculated nutrients on the save of the other edits, at most 20 components in all, and a unit mismatch or a missing energy value fails as for a saved product added to a meal.

#### Scenario: The meal changed meanwhile
- **WHEN** an edit carries a `revision` that no longer matches the meal's components
- **THEN** it fails with 409 `meal_changed` and nothing changes.

#### Scenario: Remove the last component
- **WHEN** an edit would leave the meal without a component
- **THEN** it fails with `last_component`; the client deletes the meal after its own confirmation instead.

#### Scenario: Change the meal's day, type or time
- **WHEN** the same request carries `meal` with `meal_date`, `meal_type`, `meal_time` or `logged_time_known: false`, with or without component edits
- **THEN** both are saved as one change with one undo reference; a new type moves a default time to the type's default but never a named one, a new day moves the meal, an unknown time keeps only the type, and a `meal` without edits leaves the components and origin as stored; any other key, `logged_time_known: true`, or a time together with an unknown time fails with 400 and nothing changes.

Evidence: `backend/nutrition/meal_components.py::validated_meal_changes`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_the_meal_change_and_the_component_edits_are_one_write`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_a_new_day_moves_the_meal`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_a_bad_meal_change_changes_nothing`, `backend/nutrition/meal_components.py::edited_components`, `backend/nutrition/meal_components.py::entry_components`, `backend/nutrition/diary.py::NutritionDiaryService.edit_components`, `backend/http_api/nutrition.py::NutritionPostRoutes._edit_components`; `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_a_changed_amount_is_recalculated_and_the_others_stay_as_stored`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_a_swap_keeps_the_amount_and_takes_the_new_origin`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_a_removed_component_leaves_the_rest_and_the_last_one_stays`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_a_swap_to_another_unit_is_refused_and_changes_nothing`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_an_edit_of_a_meal_that_changed_meanwhile_is_refused`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_an_added_food_and_product_are_appended_with_their_values`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_an_add_is_refused_like_the_add_of_a_saved_product`, `tests/test_nutrition_meal_components.py::MealComponentEditTests.test_the_coach_adds_a_product_and_a_food_with_the_meal_s_components`, `tests/test_nutrition_history.py::NutritionHistoryTests.test_undo_of_a_component_added_in_the_edit_restores_the_meal`; `e2e/nutrition-meal-edit.spec.js`.

### Requirement: Diary changes are recorded and undoable
The system SHALL record every diary create, correction, added product and deletion as a `nutrition_entry` change in change history, with the audit-projected fields of the entry, and SHALL let the shared undo restore the recorded state only while the entry still matches the state the change produced. A Coach turn whose applied writes are all diary tools SHALL be undoable as a whole.

#### Scenario: Undo a logged meal
- **WHEN** the athlete undoes the change that logged a meal
- **THEN** the entry is removed.

#### Scenario: Undo an added product
- **WHEN** the athlete undoes the change that added a saved product to a logged meal
- **THEN** the meal returns to its previous values.

#### Scenario: Undo a correction or deletion
- **WHEN** the athlete undoes a correction or a deletion
- **THEN** the entry returns with its earlier values, source and nutrient basis, including its composite ingredient snapshots, and local sync state.

#### Scenario: Entry edited after the change
- **WHEN** an entry was edited again after the change being undone
- **THEN** the undo is refused with a conflict and the later edit stays.

#### Scenario: Coach turn receipt
- **WHEN** a Coach turn saved, updated or deleted diary entries or logged a saved meal
- **THEN** its change summary is marked undoable.

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/change_receipts.py::_FULLY_TRACKED_TOOLS`
- `backend/history/undo_service.py::HistoryUndoService`
- `backend/nutrition/diary.py::NutritionDiaryService._create`
- `backend/nutrition/diary.py::NutritionDiaryService._update`
- `backend/nutrition/diary.py::NutritionDiaryService.add_product_to_meal`
- `backend/nutrition/diary.py::NutritionDiaryService.delete_meal`
- `backend/nutrition/diary.py::NutritionDiaryService.restore_in_transaction`
- `tests/test_nutrition_history.py::NutritionHistoryTests.test_a_coach_turn_that_logs_meals_is_undoable`
- `tests/test_nutrition_history.py::NutritionHistoryTests.test_undo_is_refused_after_a_later_edit`
- `tests/test_nutrition_history.py::NutritionHistoryTests.test_undo_of_a_correction_restores_the_previous_values`
- `tests/test_nutrition_history.py::NutritionHistoryTests.test_undo_of_a_delete_brings_the_entry_back_and_a_later_log_undoes`
- `tests/test_nutrition_history.py::NutritionHistoryTests.test_undo_of_a_logged_meal_removes_it`
- `tests/test_nutrition_history.py::NutritionHistoryTests.test_undo_of_an_added_product_restores_the_previous_meal`

### Requirement: Daily macro completeness is distinct from known subtotals
The system SHALL sum calories and counts for recorded meals while preserving unknown macronutrients as unknown. It SHALL expose known macro subtotals and the number of entries with incomplete macros rather than treating omitted values as zero.

#### Scenario: Complete day
- **WHEN** every recorded entry supplies a macro
- **THEN** that macro's daily total is the sum of the recorded values.

#### Scenario: Partially known day
- **WHEN** one of two meals lacks macros
- **THEN** affected complete totals are null, the known meal contributes to `known_macro_totals`, and the incomplete-entry count increases.

#### Scenario: Range summary
- **WHEN** the athlete requests an inclusive valid range
- **THEN** returned days with entries preserve the same completeness rules; a reversed range, or one spanning more than 366 days, is rejected with 400 rather than silently swapped or cut.

Evidence: `backend/db/repositories.py::nutrition_macro_totals`, `backend/nutrition/diary.py::NutritionDiaryService.get_range_summary`; `tests/test_nutrition_meal_times.py::NutritionMealTimeTests.test_partial_macros_keep_daily_totals_unknown_but_expose_known_sums`, `tests/test_nutrition_meal_times.py::NutritionMealTimeTests.test_range_summary_matches_partial_day_totals`, `tests/test_nutrition.py::NutritionRepositoryAndServiceTests.test_day_summary`, `tests/test_nutrition.py::NutritionRepositoryAndServiceTests.test_range_summary_and_unsynced_dates`.

### Requirement: Historical sugar and salt derive from consumption snapshots
The system SHALL compute displayed sugar and salt from the quantity and nutrient data frozen with consumption, including scaled composite portions. Unknown contributions SHALL retain an incomplete total and a separate known subtotal.

#### Scenario: Product changes after consumption
- **WHEN** a product's current nutrient definition changes after a meal was recorded
- **THEN** historical sugar and salt continue to use the consumed product snapshot, except where the athlete confirms the correction of the past meals of that product, which re-prices their snapshots with the new values (athlete, 2026-12-12, #4926).

#### Scenario: Composite or database recipe
- **WHEN** a consumed recipe contains multiple frozen ingredients or scaled portions
- **THEN** sugar and salt are calculated from each consumed quantity, including nested provenance snapshots.

#### Scenario: Missing nutrient
- **WHEN** at least one component has no sugar or salt value
- **THEN** that complete total remains null, available values appear only as a known subtotal, and the UI marks incompleteness.

Evidence: `backend/nutrition/intake_totals.py::_snapshot_values`, `backend/nutrition/intake_totals.py::add_intake_totals`, `public/nutrition.js::nutritionTotalTile`, `public/nutrition.js::nutritionMinorLine`; `tests/test_nutrition_composition.py::NutritionCompositionTests.test_sugar_and_salt_follow_consumption_snapshots_and_unknowns`, `tests/test_nutrition_composition.py::NutritionCompositionTests.test_composite_salt_sugar_scale_with_template_portions_and_week_coverage`.

### Requirement: Closed-day history preserves independent coverage
The system SHALL return 7, 14, or 84 closed days ending yesterday, keep absent intake and expenditure unknown, and calculate balances only for dates with both values. Each day's expenditure SHALL be its own "Aus deinen Daten" day total from the energy table, named by `expenditure_source` "own", with the wearable's day kept beside it (#3600). Each average SHALL report its own observed-day count.

#### Scenario: Day without an own day total
- **WHEN** the athlete recorded no meal on a historical day, or its everyday or sport part is unknown, while the wearable counted the day
- **THEN** the day's expenditure and balance remain null, the wearable's day stays readable, and the day counts toward neither expenditure nor balance coverage.

#### Scenario: Independently covered metrics
- **WHEN** intake, macros, and expenditure cover different days
- **THEN** each average uses only its known observations and the balance total counts only paired days.

#### Scenario: Unsupported period or empty history
- **WHEN** the requested period is not the integer 7, 14, or 84, or no measurements exist
- **THEN** invalid periods fail; an empty valid history contains dated gaps, null averages, and zero coverage instead of invented zero intake.

Evidence: `backend/nutrition/sync_status.py::NutritionSyncStatusService.get_week_summary`, `backend/nutrition/sync_status.py::_week_day`, `backend/nutrition/energy_view.py::own_day_totals`, `public/nutrition.js::nutritionChartDays`; `tests/test_nutrition_garmin_expenditure.py::NutritionGarminExpenditureTests.test_the_period_balance_takes_the_own_day_totals`, `tests/test_energy_view.py::SelectedDayTests.test_the_period_balance_takes_each_day_s_own_row_total`, `tests/test_nutrition_garmin_expenditure.py::NutritionGarminExpenditureTests.test_week_uses_closed_days_and_only_paired_values_for_balance`, `tests/test_nutrition_garmin_expenditure.py::NutritionGarminExpenditureTests.test_history_rejects_unsupported_periods`, `tests/nutrition-history.test.cjs::weekly chart averages observed days independently and preserves empty weeks`.

### Requirement: Measured expenditure retains date and freshness provenance
The system SHALL keep measured total, active, and resting energy distinct and return source, measurement date, sync time, and freshness for the requested day. It SHALL report a measured total only when supplied, without manufacturing it from components.

#### Scenario: Canonical measurements exist
- **WHEN** daily total, active or resting energy is available through the observation reader
- **THEN** those canonical measurements supply the day values and the running day's resting reference, while refresh status and the complete read windows remain tied to the Garmin snapshot.

#### Scenario: No canonical energy
- **WHEN** the stored Garmin snapshot has daily energy for a day but no canonical observation exists for it
- **THEN** the day's energy is unavailable; the snapshot's values are never read.

#### Scenario: Only components or malformed data exist
- **WHEN** a day has active/resting energy without a measured total, or provider data is malformed or absent
- **THEN** the measured total remains unavailable and the athlete's local diary is still readable.

#### Scenario: Targeted read that leaves a day out
- **WHEN** a targeted daily-energy refresh returns no record for a day of its range
- **THEN** the range counts as incomplete, so that day is neither marked read nor its stored summary pruned (#3157); other days retain their own freshness.

#### Scenario: A refresh mark never hides a stored total
- **WHEN** a day is marked read by a targeted refresh and a Garmin daily total is stored for it, whenever fetched
- **THEN** that total is shown; only a marked day without any stored Garmin total drops other sources' values (#3157).

Evidence: `backend/performance/daily_health.py::daily_energy_expenditure`, `backend/nutrition/sync_status.py::_filter_targeted_missing_energy`; `tests/test_nutrition_garmin_expenditure.py::NutritionGarminExpenditureTests.test_day_and_week_read_measured_energy_from_observations`, `tests/test_nutrition_garmin_expenditure.py::NutritionGarminExpenditureTests.test_malformed_garmin_snapshot_leaves_local_day_summary_available`, `tests/test_nutrition_garmin_expenditure.py::NutritionGarminExpenditureTests.test_targeted_nutrition_refresh_freshness_is_scoped_to_requested_day`, `tests/test_nutrition_garmin_expenditure.py::NutritionGarminExpenditureTests.test_a_later_refresh_mark_never_hides_a_stored_total`, `tests/test_nutrition_garmin_refresh.py::GarminNutritionRefreshTests.test_a_range_answer_without_a_day_is_incomplete`, `tests/test_performance_daily_health.py::CanonicalDailyHealthParityTests.test_expenditure_reads_every_component_from_the_observations`, `tests/test_performance_daily_health.py::CanonicalDailyHealthParityTests.test_snapshot_energy_without_observations_is_unavailable`.

### Requirement: Running-day projection is explicitly derived
The system SHALL expose a separate running-day full-day expenditure projection only when today's active energy and a valid completed resting-energy reference are available. It SHALL retain the reference date and keep this projection distinct from Garmin's measured total.

#### Scenario: Valid reference
- **WHEN** the latest positive resting-energy value within the preceding seven days lies in a fully current completed read window
- **THEN** today's active energy plus that reference produces the separate projection and reference metadata.

#### Scenario: Missing or inconsistent reference
- **WHEN** the reference is absent, outside a trusted current window, or gives a projection below today's already measured resting or total energy
- **THEN** no projected total is returned.

#### Scenario: Historical or future date
- **WHEN** the selected date is not the current athlete-local day
- **THEN** the running-day projection is absent; future dates do not acquire measured expenditure from past data.

Evidence: `backend/performance/daily_health.py::_projection_reference`, `backend/performance/daily_health.py::_projected_expenditure`, `public/nutrition.js::renderNutritionExpenditure`; `tests/test_nutrition_garmin_expenditure.py::NutritionGarminExpenditureTests.test_today_projects_persisted_resting_reference_with_current_active_energy`. Projection edge branches are inspected source evidence; this is not evidence of adaptive nutrition targets.

### Requirement: Nutrition body view preserves observations and gaps
The client SHALL expose body history under nutrition with the selectable periods 4 Wochen, 3, 6 and 12 Monate, render server-preferred body measurements, and preserve measurement dates and gaps. Detailed body-series and derived power-to-weight calculation remain governed by the performance domain.

#### Scenario: Open body history
- **WHEN** the athlete navigates to `#nutrition/body`
- **THEN** the body charts appear in nutrition with period controls and the preferred weight/body-fat series; the latest-values table keeps each original measurement date.

#### Scenario: Missing observations
- **WHEN** a date has no body measurement
- **THEN** the chart retains the gap rather than using a current profile value as historical observation.

#### Scenario: Twelve-week aggregation
- **WHEN** the athlete selects twelve weeks
- **THEN** each rolling week's chart point uses the week's latest measurement, retains its observation count and latest measurement date, draws a single measured week as a point, and leaves empty weeks as gaps; W/kg remains in the current cycling-performance table rather than a Body chart.

#### Scenario: Preferred measurements unavailable
- **WHEN** the response has no measured series from the server-preferred body source
- **THEN** the latest-values table shows missing values and empty metric charts are omitted rather than silently substituting another source or profile value.

Evidence: `backend/performance/body.py::body_history`, `public/navigation.js::NAV_ROUTES`; `e2e/body-analysis.spec.js::@responsive Body keeps old measurements dated and long gaps empty`, `tests/analysis-presentation.test.cjs::12-week body charts show the latest reading of each week and draw a single week as a point`, `e2e/body-analysis.spec.js::@responsive Body plots measurements and W/kg appears only in the cycling table`, `tests/test_nutrition_garmin_refresh.py::GarminNutritionRefreshTests.test_remote_body_refresh_keeps_body_fat_only_measurements_and_normalizes_date`. Exact body-chart runtime conformance remains unexecuted in this worker; detailed body-series calculation belongs to the performance domain specification.

### Requirement: Daily macro comparison
The diary SHALL subtly color complete macro totals outside athlete-specific daily reference ranges using the latest available weight and the day's training from the Garmin activity list, else the planned workouts of the read-only Intervals.icu calendar.

#### Scenario: Protein target
- **WHEN** a current body weight is available
- **THEN** the protein reference is 2 g/kg with a 15 percent tolerance in either direction.

#### Scenario: Protein in a deficit
- **WHEN** a current body weight is available and the profile's energy goal is lose
- **THEN** the protein reference is 1.6 to 2.4 g/kg; every other goal keeps 1.7 to 2.3 g/kg. Evidence: `tests/test_nutrition_macro_ranges.py::MacroRangeTests::test_protein_widens_to_1_6_2_4_g_per_kg_only_in_a_deficit`.

#### Scenario: Training-adjusted carbohydrate range
- **WHEN** the day's training is known
- **THEN** the base range is 3–5 g/kg below 60 minutes, 5–7 g/kg from 60 minutes, and 6–10 g/kg from 90 minutes; a hard day (a long run, a key workout, or at least ten minutes in heart-rate zones 4 and 5) raises it one range, capped at 6–10 g/kg; from 240 minutes it is 8–12 g/kg (Thomas, Erdman & Burke 2016, Table 1, #3920).

#### Scenario: Planned and completed sessions
- **WHEN** the day has completed activities in the Garmin list
- **THEN** their actual durations (a strength session's total time, other sports' moving time) count on the activity's actual date and the day's planned workouts count nothing; a day without completed activities uses its planned workouts from the calendar window.

#### Scenario: Fat reference
- **WHEN** complete fat and positive calorie totals are available
- **THEN** the reference is 20–30 percent of recorded energy as fat energy.

#### Scenario: Missing input
- **WHEN** intensity or training information is unavailable but current weight is known
- **THEN** carbohydrate comparison uses the 3–5 g/kg light-activity reference without claiming the training intensity is known.

#### Scenario: Missing weight or intake
- **WHEN** a required weight, calorie value or macro total is unknown
- **THEN** the affected comparison is not colored and no missing value is assumed.

#### Scenario: Several sessions
- **WHEN** a day has several sessions
- **THEN** their minutes add up, and one hard session raises the level by one; a session without duration, or a calendar entry that cannot be dated, keeps the carbohydrate range at 3 to 5 g/kg.

#### Scenario: Low value on the running day
- **WHEN** a complete total lies below its range
- **THEN** it is marked low only for days before today; a value above its range is marked on every day.

Detailed contract: the fat range is 20 to 30 percent of the recorded kcal divided by 9 kcal per gram. The weight is the current performance weight; without one there is no weight-based range, never the profile's stored weight (#3640). The classes are `nutrition-above-range` and `nutrition-below-range`.

Evidence: `backend/nutrition/macro_ranges.py`, `backend/http_api/nutrition.py`, `public/nutrition.js`, `tests/test_nutrition_api_and_sync.py`, `tests/nutrition-macro-ranges.test.cjs::marks complete values outside a range and avoids premature low warnings`, `e2e/nutrition-macro-ranges.spec.js`.

### Requirement: Nutrition history shows average daily calorie balance
The nutrition history SHALL show a signed average daily calorie balance alongside the total balance for the 4-week, 3-month, 6-month and 12-month views (28, 91, 182 and 365 days), with the count of days used and the period's day count.

#### Scenario: Complete deficit period
- **WHEN** all 28 days have intake and expenditure and their total balance is -8,932 kcal
- **THEN** the total remains visible and the average displays -319 kcal per day with coverage of 28 of 28 days.

#### Scenario: Partial period
- **WHEN** only some days have both intake and expenditure in either period
- **THEN** the average is the sum of those paired daily balances divided by their count, and its coverage identifies the paired days out of 14 or 84.

#### Scenario: Surplus or balanced period
- **WHEN** the paired-day total is positive or zero
- **THEN** the average retains the positive sign for a surplus or displays zero for a balanced period.

#### Scenario: No paired days
- **WHEN** no day has both intake and expenditure
- **THEN** the average is shown as unavailable with zero coverage, rather than as zero.

Evidence: `backend/nutrition/sync_status.py::NutritionSyncStatusService.get_week_summary` supplies the paired balance sum and count (`balance_kcal`, `balance_days`); `public/nutrition.js::renderNutritionWeek` derives and displays the signed average beside the total. `tests/nutrition-history.test.cjs::history displays daily balance from paired days alongside the total` covers the complete, partial, surplus, balanced, rounding-to-zero and no-paired-day cases; `e2e/nutrition-week.spec.js::@responsive nutrition week shows coverage, signed balance and missing days without fueling` and `e2e/nutrition-week.spec.js::@responsive nutrition gaps keep expenditure visible without inventing intake` cover the rendered tiles at all viewports; `tests/test_nutrition_garmin_expenditure.py::NutritionGarminExpenditureTests.test_week_uses_closed_days_and_only_paired_values_for_balance` covers the paired-day summary.

### Requirement: Entry normalization rules
The system SHALL normalize an entry to `meal_date`, `logged_at`, `meal_type`, `description` (required, cut to 500 characters), whole `kcal`, macros with one decimal, `source`, `nutrition_basis`, `logged_time_known` and `sync_state` `local`. It SHALL accept the aliases `date`, `meal_time`, `calories`, `carbs`, `carbohydrates`, `protein` and `fat`, and SHALL reject ambiguous grouped-thousands text instead of reading it as a decimal.

#### Scenario: Meal type from the clock
- **WHEN** no meal type is given and the time is known
- **THEN** the type is breakfast from 05:00, lunch from 11:00, snack from 15:00, dinner from 18:00 and snack from 23:00 to 04:59.

#### Scenario: Main meal without a time
- **WHEN** a breakfast, lunch or dinner names no time and does not declare `logged_time_known=false`
- **THEN** it is stored at 09:00, 12:00 or 18:00 on the meal date as a known time, today and on any other day.

#### Scenario: Type change of a meal at its default time
- **WHEN** a change names a new meal type but no time, and the stored time is the old type's default
- **THEN** the time moves to the new type's default (kept when the new type has none); a named time is never moved.

#### Scenario: Meal for another day without a time
- **WHEN** an entry of another type for a day other than the athlete's today names no time
- **THEN** it is stored with unknown time (the noon anchor); for today the current local time is used.

#### Scenario: Time with another date
- **WHEN** a given timestamp carries a date other than the meal date
- **THEN** its clock time is kept and its date replaced by the meal date; an unparsable time is 400.

#### Scenario: Ambiguous number text
- **WHEN** a quantity arrives as text such as "1,200", or "1.200" for kcal
- **THEN** the entry is rejected with 400 instead of reading 1.2 or 1200.

#### Scenario: Source and sync state
- **WHEN** a client sends a source outside `manual`, `voice`, `photo`, `coach`, or a `sync_state`
- **THEN** the source becomes `manual` and the sync state stays `local`.

Detailed contract: `logged_time_known` must be a boolean; with an unknown time a meal type is required ("Bei unbekannter Uhrzeit ist der Mahlzeittyp erforderlich."). A correction that names a field and its alias with different values is 400 "Widersprüchliche Werte für {feld}."; equal values are accepted. For entries with a database basis the macro aliases are ignored.

Evidence: `backend/nutrition/models.py::normalize_nutrition_entry`, `backend/nutrition/models.py::meal_type_from_hour`, `backend/nutrition/models.py::_normalize_logged_time`, `backend/nutrition/models.py::default_meal_logged_at`, `backend/nutrition/diary.py::_merged_entry`, `backend/nutrition/diary.py::_canonical_meal_changes`; `tests/test_nutrition.py::test_meal_type_from_hour`, `tests/test_nutrition.py::test_grouped_thousands_text_is_rejected_instead_of_read_as_a_decimal`, `tests/test_nutrition.py::test_zero_values_are_preserved_and_client_cannot_claim_sync_state`, `tests/test_nutrition.py::test_conflicting_alias_and_field_are_rejected_and_equal_values_accepted`, `tests/test_nutrition_meal_times.py::test_meal_for_another_day_without_a_time_has_no_known_time`, `tests/test_nutrition_meal_times.py::test_main_meal_without_a_time_takes_its_type_default`, `tests/test_nutrition_meal_times.py::test_type_change_moves_only_a_default_time`, `tests/test_nutrition_meal_times.py::test_dated_time_is_rebased_onto_the_meal_date`, `tests/test_nutrition_meal_times.py::test_unparsable_time_is_rejected_instead_of_a_known_noon`.

### Requirement: Energy block of a diary day
The system SHALL return `energy_expenditure` with every day read, and SHALL keep the diary readable when its inputs fail. Request and response shapes of the day, week and refresh routes are in `docs/api-routes.md`.

#### Scenario: Energy block
- **WHEN** a day is read
- **THEN** `energy_expenditure` has `total_kcal`, `active_kcal`, `resting_kcal`, `projected_total_kcal`, `projection_resting_kcal`, `projection_reference_date`, `source`, `measured_date`, `freshness`, `fetched_at`, `synced_at`, `provisional`, `status` (`measured` or `unavailable`), `measurement_status` and `measurement_age_days`.

#### Scenario: Failed reference inputs
- **WHEN** the weight or training data for the macro ranges cannot be read
- **THEN** the day is answered without the unavailable ranges; `macro_ranges` omits what cannot be derived.

Evidence: `backend/performance/daily_health.py::daily_energy_expenditure`, `backend/http_api/nutrition.py::NutritionGetRoutes._day_summary`, `backend/nutrition/sync_status.py::NutritionSyncStatusService.get_week_summary`; `tests/test_nutrition_api_and_sync.py::test_get_day_route`, `tests/test_nutrition_api_and_sync.py::test_day_reference_failure_preserves_diary`, `tests/test_nutrition_api_and_sync.py::test_history_period_is_forwarded`, `tests/test_nutrition_meal_times.py::test_entry_route_returns_the_change_for_undo`.

### Requirement: The energy card guards the size of a deficit and shows the expected day total
The energy card SHALL show two non-blocking notes as its last lines and, for today, an expected day total beside the total so far. Today "Offene Kalorien" SHALL price the expected day total and, without one, the total so far, the goal's `basis` naming which (#5109).

#### Scenario: Energy availability below the floor
- **WHEN** at least five of the last seven days are completely logged with priced sessions and a fat-free mass is known
- **THEN** the 7-day mean of the intake less the sessions' net exercise energy per kg fat-free mass is read as `energy_availability`, and below 30 kcal/kg FFM the card ends with "Energieverfügbarkeit (7 Tage) 27 kcal/kg FFM · unter 30"; with fewer days or without a fat-free mass there is no note. Evidence: `tests/test_energy_view.py::EnergyGuardTests::test_availability_is_the_net_intake_per_kg_fat_free_mass`, `tests/test_energy_view.py::EnergyGuardTests::test_it_needs_five_complete_days_among_seven_and_a_lean_mass`, `tests/test_energy_view.py::EnergyGuardTests::test_the_floor_fires_on_the_shown_whole_number`.

#### Scenario: Fast weight loss
- **WHEN** the 28-day weight line falls faster than 1 percent of body mass per week
- **THEN** `loss_rate` is fast and the card ends with "Gewicht fällt 1,3 %/Woche · schneller als 1 %". Evidence: `tests/test_energy_view.py::EnergyGuardTests::test_the_weight_line_falling_faster_than_one_percent_a_week_is_fast`.

#### Scenario: Expected day total
- **WHEN** today's read has every part known
- **THEN** `expected_total_kcal` is the outlined source's resting energy and everyday term, plus the latest window's mean steps and digestion, plus the sport so far and today's planned units not yet done (a session done today takes the planned unit of its sport nearest its duration, #5110) costed from their planned duration (a strength unit without one takes the mean elapsed time of the last 28 days' strength sessions, #5128), and the card shows "Tag gesamt ≈ N" directly under today's "Tag bislang" (#5115); a past day, or an unknown part, shows no row. Evidence: `tests/test_energy_view.py::ExpectedTotalTests::test_it_adds_the_usual_steps_digestion_and_the_planned_units`, `tests/test_energy_view.py::ExpectedTotalTests::test_it_is_for_today_and_known_parts_only`, `tests/test_energy_view.py::ExpectedTotalTests::test_todays_goal_prices_the_expected_day_end`, `tests/test_energy_view.py::ExpectedTotalTests::test_after_the_session_the_goal_takes_its_measured_sport`, `tests/test_energy_view.py::ExpectedTotalTests::test_a_strength_unit_without_a_duration_takes_the_usual_one`, `tests/test_energy_view.py::PlannedUnitCostTests::test_strength_takes_its_general_met_and_other_sports_their_own_rate`.

Evidence: `backend/nutrition/energy_guard.py`, `backend/nutrition/energy_expected.py`; `tests/analysis-presentation.test.cjs::the diary's usage card draws the outlined source's parts, its day total and the info behind the small i (#3252, #3703)`.

### Requirement: A marked weigh-in step is explained as probable water
The energy read SHALL carry `water_hint` for this morning's weigh-in (today's, read beside the history that ends yesterday): a hint only, with no kilogram figure, that changes no weight, trend or energy estimate. The weigh-in is marked when it lies beyond twice the robust scatter of the athlete's own weigh-ins around their trend, and at least 0.7 kg; the cause is read from yesterday against the athlete's usual 28 days, counting only completely logged days.

#### Scenario: A jump after salt or carbohydrates
- **WHEN** the weigh-in is marked upward and the previous day's logged salt or carbohydrates were clearly above the usual level
- **THEN** the hint names `up` with the causes that apply, and the weight row of Körper shows "Wahrscheinlich Wasser: gestern viel Salz und Kohlenhydrate" (or "viel Salz", "viele Kohlenhydrate") under its source line.

#### Scenario: A drop after a long session
- **WHEN** the weigh-in is marked downward after a session of at least 90 minutes and the previous day's carbohydrates were clearly below the usual level
- **THEN** the hint names `down`, and the row shows "Wahrscheinlich Wasser: gestern wenig Kohlenhydrate nach langer Einheit".

#### Scenario: Nothing to say
- **WHEN** the deviation is not marked, the direction does not match yesterday, yesterday is not completely logged, or its salt data is sparse (under half of its values report salt)
- **THEN** there is no hint, and without usable salt data the hint never names salt.

#### Scenario: The Coach reads the same hint
- **WHEN** the Coach reads the energy of a day
- **THEN** it receives the same `water_hint`, which carries `coach_note`: name the cause, give no kilogram figure, and salt binds water only for a short time and never causes tissue or fat gain.

Evidence: `backend/nutrition/water_hint.py`, `backend/nutrition/energy_view.py::read_energy_view`; `tests/test_water_hint.py`, `tests/analysis-presentation.test.cjs::body overview: the newest own body fat with its source, weight with its source, lean mass derived (#3402)`; `tests/test_coach_tool_coverage.py::test_the_energy_read_takes_the_asked_day`.

### Requirement: Loading water is no tissue
The energy model SHALL leave out the weigh-ins from the first loading day, 2 days before an A race of the calendar or a stored plan's race, to 3 days after it: the weight line, current weight, deficit, loss rate and race-day projection do not read their water as tissue (athlete F10, #4913). Past A races stay known.

#### Scenario: Körper and the hint
- **WHEN** this morning's weigh-in falls on such a day
- **THEN** it carries the hint `carb_loading` without a direction or kilogram figure, and Körper's "Änderung" still keeps every weigh-in (athlete K1).

#### Scenario: Weigh-ins around a race
- **WHEN** the race is on the 25th
- **THEN** the weigh-ins of the 23rd to the 28th count in no weight line, and on such a morning the weight row shows "Wasser vom Kohlenhydrat-Laden: zählt nicht im Gewichtstrend" beside that morning's weigh-in.

Evidence: `backend/nutrition/race_plan.py::loading_water_days`, `backend/nutrition/energy_inputs.py::read_energy_inputs`, `backend/nutrition/water_hint.py::water_hint_for_today`; `tests/test_nutrition_race_plan.py`, `tests/test_energy_inputs.py`, `tests/test_water_hint.py`.

### Requirement: Fuelling of long sessions
The system SHALL read, for every Garmin activity of the last 8 weeks of at least 90 minutes, and every shorter one with a linked entry, the carbohydrates, drink and sodium (39.3 % of logged salt) per hour during it, Garmin's sweat loss per hour, the carbohydrates before it per kg body weight with their lead time, and the advised step by duration (Thomas, Erdman and Burke 2016). It stores nothing; `GET /api/nutrition/session-fuelling` and the MCP `read_nutrition` with `sessions` serve it (#4912).

#### Scenario: A long run with gels and drinks
- **WHEN** 100 g of carbohydrates and 500 ml are logged during a 2:30 h run
- **THEN** the read shows 40 g/h and 200 ml/h, the 30-60 g/h step, and an unknown carbohydrate value keeps the rate unknown, never 0.

#### Scenario: Verpflegung card
- **WHEN** the Verpflegung tab is open and the read holds sessions
- **THEN** the card "Verpflegung lange Einheiten" sits under the race week card (#4984) with one row per session, newest first: date, sport, duration and the g/h value, a 0-120 g/h bar with the advised band dashed (none for the steps without a gram rate), the drink, Garmin sweat and sodium per hour and the carbohydrates before per kg with their lead time; an unknown value shows "–", a session without a logged entry during it says "Nichts während der Einheit eingetragen", a value above 90 g/h adds "noch nicht gesichert", and without a session the tab says "Keine langen Einheiten in den letzten 8 Wochen.".

Evidence: `backend/nutrition/session_fuelling.py::read_long_session_fuelling`, `public/nutrition.js::renderNutritionFuelling`; `tests/test_nutrition_session_fuelling.py`, `tests/nutrition-history.test.cjs::the Verlauf's fuelling card shows each long session's carbohydrates per hour against the advised band`.

### Requirement: Entries belong to a session by time or by a chosen link
An entry with a known time SHALL count by its time, whatever its meal type: before from 4 h ahead of the start to 15 minutes before it, during from then to the end; a time inside another session belongs to that one. A `pre_session` or `during_session` entry MAY be linked to a Garmin activity (`session_id`, partly reversing #4866); a chosen link or "no session" SHALL win over the time until a change names `session_id` again or the entry leaves the slot.

#### Scenario: Link to an activity
- **WHEN** a during-session entry names a Garmin activity id that the list does not hold
- **THEN** it is refused with 400 `session_not_found`; a known id is stored as chosen and undo restores it.

#### Scenario: Entries without a link
- **WHEN** an entry has no chosen link
- **THEN** it is stored as before and counts only by its time.

#### Scenario: Link in the diary
- **WHEN** the diary shows a `pre_session` or `during_session` entry
- **THEN** the day read carries its `session` (`id`, `sport`, `started_at_local`, `elapsed_duration_s`, `automatic`: its chosen link, else the one its time falls around, else null) and the day's activities as `sessions`; the card shows "Einheit: {sport} · {time} · {duration}" with " (automatisch)" by time or "Einheit: keine", and "Einheit ändern" or, without a session, the day's activities and "Keine" send `POST /api/nutrition/entry/session` (`session_id` an activity id or null; CSRF, receipt and undo).

Evidence: `backend/nutrition/session_fuelling.py::read_long_session_fuelling`, `backend/nutrition/session_fuelling.py::assign`, `backend/nutrition/session_fuelling.py::entry_sessions`, `backend/nutrition/sync_status.py::_add_sessions`, `backend/nutrition/diary.py::NutritionDiaryService._linked`, `public/nutrition.js::nutritionSessionBlock`; `tests/test_nutrition_session_fuelling.py`, `tests/nutrition-history.test.cjs::a diary card names the session of a slot entry and links the one the athlete picks`.

### Requirement: Meal plan facts
The system SHALL read, for today to today + 7, each day's kcal target (priced as tomorrow's, with the goal's deficit of that day), its macro ranges and 2 g/kg protein target, its planned Intervals.icu sessions with fuelling windows, today's intake so far, and the meals of the last 28 days grouped with count, usual type, time, amount, nutrients, fibre and energy shares (#4932). The app plans nothing itself.

#### Scenario: A usual meal before a session
- **WHEN** a usual meal takes 60 % of its energy from carbohydrate, 10 % from fat and 15 % from protein and its fibre is unknown
- **THEN** it suits the window before a session (at least 50 % carbohydrate, at most 25 % fat and protein, at most 8 g fibre) and names the fibre as missing.

#### Scenario: Windows around planned sessions
- **WHEN** a 2 h ride starts at 08:00 and another at 17:00
- **THEN** the first ride, long as the session fuelling list counts it (#4912), has 1-4 g/kg carbohydrates 1-4 h before it, the staged g/h during it and a window to 12:00 after it with 1.0-1.2 g/kg per hour until 14:00; the second, with no session within 8 h after it, has the window without a gram target.

Evidence: `backend/nutrition/meal_plan.py::MealPlanService.facts`; `tests/test_nutrition_meal_plan.py`.

### Requirement: Meals and snacks per day type
The profile SHALL hold the meals (1 to 6) and snacks (0 to 4) a meal plan has on a training day and on a rest day, set in Körper under "Energieziel" and saved at once (#5010). Each meal plan day SHALL carry its `day_type` (training with a planned Intervals.icu session, else rest) and, when set, its `meal_count`; `check_meal_plan` SHALL count the day's meals and snacks (one per meal type and time; snack, pre_session and during_session are snacks) against it as information only.

#### Scenario: A training day with two snacks
- **WHEN** a training day wants 3 meals and 2 snacks and the check holds breakfast, lunch, dinner, a pre-session and a during-session item
- **THEN** `meal_count` finds 3 meals and 2 snacks and `matches` is true; without dinner it is false; with an item without meal type it is null.

Evidence: `backend/athlete/profile.py::MEAL_COUNT_FIELDS`; `backend/nutrition/meal_plan.py::meal_structure`; `tests/test_nutrition_meal_plan.py`; `e2e/energy.spec.js`.

### Requirement: A day's fibre in the meal plan
Each meal plan day and `check_meal_plan` SHALL give the day's fibre from known values with the count of entries without fibre (#4998): a floor of 30 g (DGE), reached only from known grams; on a race day and the day before no floor and a note above 15 g; on a day with a session of 90 minutes or more a note above 25 g. The bundled BLS carries total fibre.

#### Scenario: The evening before a race
- **WHEN** the day before a race holds 18 g of known fibre
- **THEN** it has no floor and its note reads above 15 g.

Evidence: `backend/nutrition/meal_plan.py::fibre_check`; `tests/test_nutrition_meal_plan.py`; `tools/extract_bls.py`.

### Requirement: Today's past drafts
For today, "Tag mit Plan", the plan pack and `check_meal_plan` SHALL count only drafts whose time is still ahead (an untimed draft is ahead) (#5032). A draft whose time has passed without "Gegessen" SHALL count nowhere, show greyed as "nicht übernommen" and still expire at the end of the day. The tiles SHALL name "Ziel ganzer Tag" and the distance; today "Offene Kalorien" name the same expected day end, "Ziel bis jetzt" only without one (#5109).

#### Scenario: Logged by hand instead of taken over
- **WHEN** at 12:00 today a meal of 2,000 kcal was logged by hand and the drafts of 08:00 (700 kcal) and 19:00 (900 kcal) stand
- **THEN** the plan sums 2,000 + 900 kcal and the 08:00 draft is greyed "nicht übernommen".

Evidence: `backend/nutrition/meal_plan.py::past_draft`; `tests/test_nutrition_meal_plan.py`; `e2e/nutrition-drafts.spec.js`.

### Requirement: Carbohydrates the evening before a long or hard session
A meal plan day whose next day has a planned session of at least 90 minutes or at least 85 % intensity SHALL carry `evening_before` with its reason (long or hard) and 1.5 g/kg carbohydrate in g (athlete, 2026-12-15, #4999). `check_meal_plan` SHALL then report `evening_carbs`: the dinner items' carbohydrate against 1.5 g/kg as a note, unknown without carbohydrate or weight. The day's carbohydrate range SHALL stay unchanged.

#### Scenario: A long ride tomorrow
- **WHEN** tomorrow holds a 2 h ride and a 70 kg athlete's dinner has 80 g carbohydrate
- **THEN** today carries `evening_before` with 105 g, and the check reports 1.14 g/kg with `below` true; a 45 min easy ride tomorrow marks nothing.

Evidence: `backend/nutrition/meal_plan.py::evening_before`, `backend/nutrition/meal_plan.py::evening_carbs`; `tests/test_nutrition_meal_plan.py`.

### Requirement: The diary's evening line
A diary day with drafts whose plan carries `evening_carbs` SHALL show it under "Tag mit Plan" as one line naming the session, the gram minimum and the dinner's planned carbohydrate, without a verdict (#5060).

#### Scenario: A hard run tomorrow
- **WHEN** today has drafts and tomorrow holds "Schwellenlauf" at 90 % for a 71 kg athlete whose dinner plans 84 g
- **THEN** "Tag mit Plan" shows "Abend vor Schwellenlauf: Abendessen ≥ 107 g KH · geplant 84 g"; a day before an easy session shows no line.

Evidence: `backend/nutrition/meal_plan.py::evening_session`, `public/nutrition.js::nutritionEveningText`; `tests/test_nutrition_meal_plan.py`, `tests/nutrition-history.test.cjs`, `e2e/nutrition-drafts.spec.js`.

### Requirement: Meal plan week and changed targets
The meal plan facts SHALL mark today to today + 3 `plan` "full" and today + 4 to + 7 "skeleton" for dinners and pots (#4994). Saving or editing a draft SHALL keep its day's kcal target and carbohydrate range for all drafts of that day, inside the draft's own transaction; a day whose kcal target or a carbohydrate bound moved more than 5 % since then SHALL carry `target_changed` (old and new target, moved `fields`) in the facts and the diary's `plan`.

#### Scenario: An unreadable target
- **WHEN** the day's target cannot be read while a draft is saved
- **THEN** the draft is saved and keeps no target.

#### Scenario: The target moved after planning
- **WHEN** a draft for tomorrow was saved against 2500 kcal and tomorrow's target is now 2700 kcal with the same carbohydrate range
- **THEN** tomorrow carries `target_changed` with both targets, and none once the target is back within 5 %; a refused draft save keeps no target.

Evidence: `backend/nutrition/meal_plan.py::target_changed`; `tests/test_nutrition_meal_plan.py`; `tests/test_nutrition.py`.

### Requirement: Balanced meal plans by food groups and habits
The meal plan facts SHALL rank usual meals and foods by the ISO weeks they were eaten in and mark one eaten in a single week `recent`. They SHALL report the food groups of the week ahead and the last 7 days against the DGE 2024 weekly floors, the fat sources, and lunches and dinners on more than 3 planned days (#4993). A floor SHALL read `reached` from known grams only; meals of unknown group or grams are counted, never fulfilled.

#### Scenario: A spike is no habit
- **WHEN** wheat rolls were eaten six times on 2 days of one week and oats once a week for 3 weeks
- **THEN** the oats rank first and the rolls are `recent`.

#### Scenario: Unknown is never reached
- **WHEN** the week holds 3800 g of vegetables and a 900 kcal draft without a food
- **THEN** the floor of 3850 g is `open` and `unknown` counts the draft; with 3900 g it is `reached` and the draft stays unknown.

#### Scenario: A repeated dinner
- **WHEN** a saved meal is planned as dinner on 4 days
- **THEN** `variety` lists it, unless the saved meal is a pot (has a cooked weight).

Evidence: `backend/nutrition/food_groups.py`; `backend/nutrition/meal_plan.py::usual_meals`, `backend/nutrition/meal_plan.py::group_windows`, `backend/nutrition/meal_plan.py::variety`; `tests/test_food_groups.py`, `tests/test_nutrition_meal_plan.py`.

### Requirement: Dairy, oily fish and iron carriers per week
The plan pack's `groups.week` and `groups.last_7_days` SHALL carry `carriers` (#5005): dairy (milk, products, calcium-fortified plant drinks) in portions against 14, oily fish against 1, and the grams of the iron carriers (meat, legumes, whole grain, leafy vegetables) without a target. A target SHALL read `reached` from known portions only; each day's `groups`, also in `check_meal_plan`, SHALL carry the day's known portions. No blood value and no mg SHALL be named.

#### Scenario: Unknown is never a portion
- **WHEN** the week holds 3250 ml of milk (13 portions of 250 g) and a draft without a food
- **THEN** dairy is `open` at 13.0 of 14 and `unknown` counts the draft; with 3500 ml it is `reached`.

Evidence: `backend/nutrition/food_groups.py::carrier`, `backend/nutrition/meal_plan.py::group_window`; `tests/test_food_groups.py`, `tests/test_nutrition_meal_plan.py`.

### Requirement: Saturated fat from labels
The system SHALL store a product's saturated fat per basis from the label of an own product, Open Food Facts and BLS (#5045). Unknown SHALL stay empty, never 0, and never make a product incomplete; a component without fat SHALL count 0. The day line and `groups.*.saturated` SHALL count only the components that state it, with the entries without.

#### Scenario: One label states it, another does not
- **WHEN** one meal states 4 g saturated fat of 12 g fat and 300 kcal, and another states none
- **THEN** `saturated` reads 33 % of the known fat, 12 % of the energy and one entry without, and the other meal is never counted as 0.

Evidence: `backend/nutrition/food_groups.py::saturated_fat`, `backend/nutrition/intake_totals.py::_per_basis`, `backend/db/repositories.py::CORE_NUTRIENT_COLUMNS`, `public/nutrition.js::nutritionGroupList`; `tests/test_food_groups.py`, `tests/test_nutrition_products.py`.

### Requirement: Plan versus actual counters for the Coach
The plan pack SHALL carry `plan_vs_actual` (#5006), derived from the change history of the last 56 days without a schema: per product, database food or saved meal how often its drafts were planned, eaten, changed, expired or removed, with `window_days` and `since`. An item whose drafts expired or were removed three times in the last 28 days and that was not eaten since the oldest of them SHALL rank behind the habits in `usual_meals` and `usual_foods`. The app SHALL show nothing of it.

#### Scenario: Planned and never eaten
- **WHEN** a product's drafts expired three times in four weeks and none was eaten
- **THEN** it carries `planned_not_eaten` 3 and ranks behind the habits; once a draft of it is eaten, or the product is logged directly on or after the oldest lost draft's day, the mark is gone.

Evidence: `backend/nutrition/meal_plan.py::plan_counters`, `backend/nutrition/meal_plan.py::plan_vs_actual`, `backend/change_history.py::entity_changes`; `tests/test_nutrition_meal_plan.py`, `tests/test_nutrition.py`.

### Requirement: Planned energy availability and deficit per day
A full plan day (today to +3) holding breakfast, lunch and dinner, and `check_meal_plan` for such a day, SHALL carry `energy_availability` (#4997): planned intake less the estimated training energy (today's the sport so far plus the open units) per kg fat-free mass, `status` below_30 or below_45; every plan day `planned_deficit` with its protection. Unknown inputs, a part day and a skeleton day SHALL leave availability out. "Tag mit Plan" SHALL show them as tiles only when present.

#### Scenario: Day without lunch
- **WHEN** a full day holds a breakfast and a dinner only
- **THEN** it has no `energy_availability`; with all three meals, 2,699 kcal against 900 kcal training and 60 kg fat-free mass read 29 kcal/kg, `below_30`.

Evidence: `backend/nutrition/meal_plan.py::energy_facts`, `backend/nutrition/energy_guard.py::day_availability`; `tests/test_nutrition_meal_plan.py`, `e2e/nutrition-drafts.spec.js`.

### Requirement: Draft meals can be turned off
The profile field `meal_drafts` SHALL be on when empty and off at `off`, set only by the athlete in Körper "Mahlzeitenvorschläge" (#5085). While off, stored drafts SHALL be kept but read nowhere (diary, plan, food groups, shopping list, pot remainders, packs), every new, copied or template-planned draft SHALL be refused with `meal_drafts_off` before any write, and the plan and shopping packs SHALL carry `meal_drafts`.

#### Scenario: Claude plans while drafts are off
- **WHEN** drafts are off and Claude calls `save_nutrition_entry` with `planned`, `copy_meals_as_drafts` or `apply_week_template`
- **THEN** each is refused with `meal_drafts_off` and no row is written; turned on again, the kept future draft shows again.

Evidence: `backend/athlete/profile.py::meal_drafts_on`, `backend/nutrition/diary.py::require_drafts`, `backend/nutrition/wiring.py::_draft_rows`, `backend/nutrition/wiring.py::_draft_history`, `public/energy.js::mealDraftsRow`, `public/nutrition.js::nutritionDraftsOn`; `tests/test_mcp_writes.py`, `tests/test_coach_tool_coverage.py`, `tests/test_athlete_profile.py`, `e2e/nutrition-drafts.spec.js`.

### Requirement: The deficit a plan yields
The tile "Defizit mit Plan" SHALL show the deficit the plan yields: the day's deficit plus the whole day's target less eaten and planned, with the day's deficit as "Ziel", and "kein Defizit" with the surplus when nothing is left (#5085).

#### Scenario: Plan over the target
- **WHEN** eaten and planned hold 3,880 kcal against a whole day's target of 3,527 kcal with a 490 kcal deficit
- **THEN** the tile reads "137 kcal" with "Ziel 490 kcal · kein geschützter Tag"; at 4,137 kcal it reads "kein Defizit" with "120 kcal Überschuss".

Evidence: `public/nutrition.js::nutritionPlanDeficit`; `tests/nutrition-history.test.cjs`, `e2e/nutrition-drafts.spec.js`.

### Requirement: Favourites, exclusions and new foods in meal plans
The meal plan facts SHALL name starred saved meals, products and database foods as `favorites` and those marked "nicht vorschlagen" as `not_suggested`, and leave the latter out of every other list, a usual meal with only excluded components included (#4993). `check_meal_plan` SHALL resolve a `food_id` item from stored data without network or write and label each item `values` `referenced` or `own`. A draft with a food no confirmed meal used SHALL carry `new_foods`.

#### Scenario: Not suggested
- **WHEN** a starred product is marked "nicht vorschlagen"
- **THEN** it leaves `favorites`, `usual_meals`, `usual_foods` and `saved_meals` and is named in `not_suggested`; clearing the flag brings it back.

#### Scenario: A stored food is checked offline
- **WHEN** a day holds a `food_id` of an Open Food Facts food stored 200 days ago
- **THEN** the check uses the stored values and calls no database; an unstored id answers 404.

#### Scenario: A new food
- **WHEN** a draft holds a product no confirmed meal used
- **THEN** it names the product in `new_foods` and counts once in `new_dishes_planned`; after a confirmed meal used the product, neither shows it.

#### Scenario: Referenced and own values
- **WHEN** a day holds 50 g of a database oat food by `food_id` and an item with stated numbers
- **THEN** the first has the database's 174 kcal and `values` `referenced`, the second `own`.

Evidence: `backend/nutrition/meal_plan.py::favorites`, `backend/nutrition/meal_plan.py::new_foods`; `backend/nutrition/catalog.py::set_not_suggest`, `backend/nutrition/meal_library.py::set_template_flag`; `tests/test_nutrition_meal_plan.py`, `tests/test_nutrition_history.py`.

### Requirement: Food groups, favourites and new dishes in the app
The diary SHALL list the weekly food-group floors of the plan week in the closed block "Lebensmittelgruppen" above the meals (#5069) from its own read after the day is drawn, never from the day's read, and leave the list out when that read fails (#4993). A draft with a never-eaten food SHALL carry the chip "neu". Product and saved-meal cards SHALL toggle the star and "Nicht vorschlagen", and an own product SHALL take a "Lebensmittelgruppe".

#### Scenario: Floors in a closed block
- **WHEN** a day with drafts is drawn
- **THEN** `GET /api/nutrition/plan/groups` is read for it and each floor, in the block "Lebensmittelgruppen" the athlete opens, shows "<known> von <floor> g" with a bar capped at the floor; a failing read leaves no block and no message.

#### Scenario: Excluded in the list
- **WHEN** the athlete presses ⊘ on a product card
- **THEN** the card shows "nicht vorschlagen" and the receipt offers "Rückgängig".

#### Scenario: A draft becomes a saved meal
- **WHEN** the athlete presses "Als Mahlzeit speichern" on a draft
- **THEN** the composer opens with the draft's name, foods and amounts; saving is the usual template save.

Evidence: `public/nutrition.js::nutritionGroupList`, `public/nutrition.js::nutritionFlagButton`, `public/nutrition-templates.js::openNutritionComposeFromDraft`; `backend/nutrition/meal_plan.py::draft_groups`, `backend/nutrition/catalog.py::_manual_group`; `tests/nutrition-history.test.cjs`, `tests/nutrition-lookup-status.test.cjs`, `tests/nutrition-meal-compose.test.cjs`, `tests/test_nutrition_meal_plan.py`, `e2e/nutrition-drafts.spec.js`, `e2e/nutrition.spec.js`.

### Requirement: The diary's order and its closed blocks
The diary SHALL stand in this order (#5069): the day's totals, "Offene Kalorien", the closed blocks "Tag mit Plan" (#5085), "Energieverbrauch", "Defizit der Woche" and "Zählt für dein Modell", the closed "Lebensmittelgruppen", the one-tap meals, the meals. A closed block SHALL keep its key value in its title row ("Energieverbrauch" its title alone, #5115) and remember on the device whether it was left open. No number, target or method changes.

#### Scenario: The plan closed with drafts ahead
- **WHEN** today has drafts ahead and an energy goal
- **THEN** "Offene Kalorien" show the expected day end's target (#5109), the closed "Tag mit Plan" names "353 kcal über Ziel" (or "noch 400 kcal") and "Ziel geändert" when the target moved since planning, and opened it shows "Offene Kalorien mit Plan", "Ziel ganzer Tag" less "gegessen + geplant" (the plan's Energie tile), with its own bar, orange over the target, above its tiles (#5085).

#### Scenario: Blocks keep their state
- **WHEN** the athlete opens "Lebensmittelgruppen" and returns to the diary later
- **THEN** it is open again, and every block the athlete did not open is closed.

Evidence: `public/energy.js::energyGoalStrip`, `public/energy.js::energyPlanGoal`, `public/nutrition.js::nutritionPlanFold`, `public/energy.js::energyDiaryCards`, `public/components.js::diaryFold`; `tests/analysis-presentation.test.cjs`, `tests/nutrition-history.test.cjs`, `e2e/nutrition-drafts.spec.js`, `e2e/energy.spec.js`.

### Requirement: Race fuelling plan
The system SHALL store one race fuelling plan per race day (schema v37), written by the app's editor (`POST /api/nutrition/race-plan`) or by an MCP client with the Schreibend credential and scope `local_race_plan` (`save_race_fuelling_plan`), replacing that day's plan with a change-history entry and a receipt; undo restores the earlier plan or removes a new one (#4913). A plan holds name, start, duration, an optional g/h target and at most 60 steps.

#### Scenario: Delete a plan in the app
- **WHEN** the athlete confirms "Verpflegungsplan löschen" in the editor
- **THEN** `POST /api/nutrition/race-plan/delete` removes it with a receipt whose undo puts it back; no MCP tool deletes a plan.

#### Scenario: Invalid plan
- **WHEN** a plan names a past race day, an unknown field, a step without a whole minute or an amount out of range
- **THEN** it is refused with 400 `invalid_race_plan` and nothing is stored.

Evidence: `backend/nutrition/race_plan.py::RaceFuellingPlanService`, `backend/nutrition/race_plan.py::validated_plan`, `backend/db/race_plan_store.py`; `tests/test_nutrition_race_plan.py`.

### Requirement: Race week
The system SHALL read for the next A race of the calendar window, else the first stored plan: loading of 10-12 g/kg on each of the 2 days before it against the diary, a pre-race meal of 1-4 g/kg 1-4 h before the start, the plan's g/h against the duration step, and whether a run of at least 90 minutes in the last 8 weeks reached 90 % of it and the athlete marked it `good` (athlete, 2026-12-12; #4925). `GET /api/nutrition/race-week` and MCP `read_nutrition` with `race` true serve it.

#### Scenario: Not rehearsed
- **WHEN** the plan asks 75 g/h and the best long run reached 66 g/h
- **THEN** the rehearsal is `not_rehearsed` with 66 g/h as the best value; without a race the read is `race: null`.

#### Scenario: Loading days fill from the diary
- **WHEN** the race is in 5 days, the athlete weighs 70 kg and logged 500 g on the first loading day
- **THEN** that day shows 700-840 g with 500 g logged, and the pre-race meal 70-280 g.

Evidence: `backend/nutrition/race_plan.py::read_race_week`, `backend/nutrition/race_plan.py::rehearsal`; `tests/test_nutrition_race_plan.py`.

### Requirement: Race week card and loading foods
The system SHALL show the race week at the top of the Verpflegung tab (one line in the Tagebuch opens it) while a race is read, offline from the view cache, with each loading day's logged fibre and fat (unknown stays unknown) and `loading_foods`: the athlete's own products and saved meals of 12 weeks with at least 20 g carbohydrate and a known fibre value, the 10 with most carbohydrate per fibre first; the editor saves the plan (#4913, #4929).

#### Scenario: Ranking
- **WHEN** a food has 0 g fibre, another 70 g carbohydrate on 1 g, and a third 15 g carbohydrate
- **THEN** the fibre-free food ranks first, the second follows, the third is left out.

Evidence: `backend/nutrition/race_plan.py::loading_foods`, `backend/http_api/nutrition.py::NutritionPostRoutes._save_race_plan`; `tests/test_nutrition_race_plan.py`, `tests/nutrition-race.test.cjs`.

### Requirement: Gut tolerance per session
The system SHALL store per Garmin activity the athlete's gut tolerance (schema v38, #4925): `good`, `mild` or `stopped`, with optional symptoms from a fixed list and no free text. The app and MCP set or change it with receipt and undo, never delete it. The session read shows it with a table per product (sessions, highest g/h, `good` count); a rehearsal run counts only when marked `good`.

#### Scenario: Unknown activity or mark
- **WHEN** a mark names an activity outside the Garmin list, or a mark or symptom outside the lists
- **THEN** it is refused with 400 `session_not_found` or `invalid_tolerance` and nothing is stored.

Evidence: `backend/nutrition/session_tolerance.py`, `backend/db/session_tolerance_store.py`; `tests/test_nutrition_session_fuelling.py`.

### Requirement: Caffeine in the race plan
The system SHALL read a plan step's caffeine from its linked own product's optional `caffeine_mg` (0-1000 per basis, in `details`), scaled by the step's carbohydrates over the product's; unknown stays unknown, never 0. The read gives each step, the known total with `unknown_steps`, mg/kg and the reference of 3 mg/kg 60 min before the start, 1-2 mg/kg late from 2 h, 6 mg/kg most and EFSA 200 mg at once and 400 mg a day. Nothing is proposed or stored (athlete, #4930).

#### Scenario: A gel and an unlinked step
- **WHEN** a gel holds 100 mg and 50 g carbohydrate per basis, a step has 25 g of it and another step has no product link
- **THEN** the first step is 50 mg, the second unknown, and the total reads 50 mg with 1 unknown step.

Evidence: `backend/nutrition/race_plan.py::caffeine`, `backend/nutrition/catalog.py::_caffeine`; `tests/test_nutrition_race_plan.py`, `tests/test_nutrition_products.py`, `tests/nutrition-race.test.cjs`.

### Requirement: Diary day mark
The system SHALL let the athlete mark a diary day `complete` or `exclude` for the energy model (schema v39, #4922); the mark replaces the completeness rule for that day. The app (`PUT /api/nutrition/day-mark`) and the Schreibend MCP credential (`set_diary_day_mark`) set or clear it with receipt and undo.

#### Scenario: Marked day
- **WHEN** a day is marked `complete` with at least one entry, or `exclude`
- **THEN** every figure built on complete days counts the first whatever its entries and intake and leaves out the second, whose weigh-in stays; the anomaly list ignores the mark.

#### Scenario: Refused mark
- **WHEN** a mark names a day after today, an unknown mark, or `complete` on a day without entries
- **THEN** it is refused with 400 `invalid_day_mark` or `day_mark_without_entries` and nothing is stored.

Evidence: `backend/nutrition/diary_day_marks.py`, `backend/nutrition/energy_balance.py::day_reason`; `tests/test_nutrition_day_marks.py`, `tests/test_energy_balance.py`.

### Requirement: Pot remainders
The system SHALL let the athlete record that a saved pot (a saved meal with `cooked_weight_g`) was cooked today with the weighed cooked weight (schema v41, #5000); the app (`POST /api/nutrition/pot-cook`, "Heute gekocht") and the Schreibend MCP credential (`save_pot_cook`) store it with receipt and undo, a new cook replacing the earlier one. The plan pack lists the pots cooked in the last 3 days with their remainder.

#### Scenario: The remainder
- **WHEN** a pot is listed
- **THEN** `remaining_g` is the cooked weight minus the cooked grams of the pot eaten since the cook day; an entry logged from the pot carries its id, an earlier entry is matched by the saved meal's name before " · " and counted in `name_derived_g`, and an entry whose grams cannot be read is counted in `unknown_entries`; its draft meals are `planned_g`, never subtracted; `use_by` is the cook day + 3 days; the note says it holds only when every portion is logged.

#### Scenario: A portion is eaten
- **WHEN** a pot of 2400 g was cooked today and 350 g of it and a quarter of it are logged
- **THEN** its remainder is 2400 − 350 − 600 g, a later cook resets it, and entries before the cook day count nowhere.

#### Scenario: A pot is gone
- **WHEN** the remainder reaches 0 or the day is after `use_by`
- **THEN** the pack no longer lists the pot and the dialog reads "Kein Kochtag eingetragen.".

Evidence: `backend/nutrition/pot_cooks.py`; `tests/test_nutrition_pot_cooks.py`, `tests/nutrition-meal-compose.test.cjs`, `e2e/saved-meals.spec.js`.

### Requirement: Copy meals into drafts
The system SHALL copy chosen eaten meals of any day as draft meals of one day from today to today + 7 (#5004): `POST /api/nutrition/entry/relog` with `ids`, `planned` true and `meal_date`, and the Schreibend MCP tool `copy_meals_as_drafts`. Each draft keeps the meal's clock time (or its unknown time), type, values and nutrient basis; a draft is never a source and nothing is sent to Intervals.icu. The diary's "Tag kopieren" sheet offers it for a past day.

#### Scenario: A planned copy
- **WHEN** a copy or an applied week template plans a draft
- **THEN** the draft keeps its day's target like every saved draft (#4994), so a later change of the target shows.

#### Scenario: Refused copy
- **WHEN** an id is unknown, names a draft, more than 30 ids come, or the target day lies outside today to today + 7
- **THEN** it is refused with 404, 400, 400 `too_many_meals` or 400 `draft_out_of_range` and no draft is written.

Evidence: `backend/nutrition/frequent_meals.py::FrequentMealsService.relog`; `tests/test_frequent_meals.py`, `tests/test_coach_tool_coverage.py`, `e2e/nutrition-drafts.spec.js`.

### Requirement: Week templates
The system SHALL keep at most one week template per type `build`, `recovery` and `taper` (#5004), made from the eaten meals of yesterday and the 6 days before (never a draft) and stored in key/value state. The app (`/api/nutrition/week-templates`, "Wochenvorlagen") and the Schreibend MCP tools `save_week_template` and `apply_week_template` save and plan one; a template save has no undo.

#### Scenario: A saved type
- **WHEN** a save names a type that already has a template and does not say `replace` true
- **THEN** it is refused with 409 `week_template_exists` and the template stays as it was.

#### Scenario: Replacing over MCP
- **WHEN** an MCP save says `replace` true
- **THEN** the write gate denies it with `impact_not_confirmed`; replacing stays in the app, after its question.

#### Scenario: Applying a template
- **WHEN** a template is applied from a start day
- **THEN** day 0 is planned on that day, day 1 on the next and so on as drafts, only for days from today to today + 7, and the answer names the days planned and skipped.

#### Scenario: A large plan over MCP
- **WHEN** an MCP apply would create more than 30 drafts
- **THEN** it is refused with 400 `too_many_drafts` before any draft is written, and the week is planned in parts with `days` (template days 1 to 7); the app has no cap.

#### Scenario: A day with a draft
- **WHEN** a template is applied and a day of it already holds a draft
- **THEN** that day is skipped with `drafts_exist` and its drafts stay as they were; once they are deleted, the same call plans it.

Evidence: `backend/nutrition/week_templates.py`; `tests/test_frequent_meals.py`, `tests/test_coach_tool_coverage.py`, `e2e/nutrition-drafts.spec.js`.

### Requirement: The check of a proposed meal day
The MCP read tool `check_meal_plan` SHALL return the exact sums of a proposed day of today to today + 7 (saved products, saved meals or stated values), with what the day already holds, against the day's targets and session windows (#4932); it reads only local records and stores nothing.

#### Scenario: A proposed day is checked
- **WHEN** a client checks a day of 150 g of a saved product at 07:00 and a saved meal at 12:30 before a 2 h ride at 16:00
- **THEN** the result holds each item's nutrients, the proposed, eaten and total sums, each against its range or the kcal target, and the carbohydrates before and during the ride; an unknown nutrient keeps its sum unknown, never 0, and an item without a time leaves a window's check unknown.

Evidence: `backend/nutrition/meal_plan.py::MealPlanService.check`; `tests/test_nutrition_meal_plan.py`.

### Requirement: Draft meals of a meal plan
A diary entry MAY be a draft meal (`planned`) for today to today + 7, saved by an MCP client within the Schreibend scope or in the app (#4932). A draft SHALL count nowhere (day totals, ranges, the energy model, completeness, product usage, the Intervals.icu totals) until the athlete takes it over as eaten, by one tap or by the client on the athlete's word; a later day's draft cannot be eaten yet. Drafts of past days SHALL expire, each delete recorded in the change history without a receipt.

#### Scenario: A draft is taken over
- **WHEN** a dinner draft of 700 kcal is saved for today and then taken over with 650 kcal
- **THEN** the day's totals and the Intervals.icu totals do not change until it is eaten, and then hold 650 kcal at the time of the tap (athlete decision), or at a time the client names.

Evidence: `backend/nutrition/diary.py::NutritionDiaryService.confirm_draft`, `backend/db/repositories.py::NutritionRepository.list_by_range`; `tests/test_nutrition.py`, `tests/test_intervals_nutrition_push.py`.

### Requirement: Planning drafts in the diary
The diary SHALL offer "+ Entwurf" for today to today + 7 (the athlete's "+ Mahlzeit" stays for today and the past) and save the draft through the entry and saved-meal routes with `planned`; a draft is never queued offline. A day with drafts SHALL carry `plan` (#4978): what it holds and plans (eaten + drafts) against its targets, answered by the same service as `check_meal_plan` for that day.

#### Scenario: Planned totals against targets
- **WHEN** a day holds a 520 kcal breakfast and drafts of 1,470 kcal
- **THEN** the diary shows the four tiles with 1,990 kcal against the day's kcal target and the macros against their ranges, and `plan` equals the `check_meal_plan` answer for the same drafts.

Evidence: `backend/nutrition/meal_plan.py::MealPlanService.draft_day`, `backend/http_api/nutrition.py::NutritionGetRoutes._plan_of`; `tests/test_nutrition_meal_plan.py`, `tests/test_nutrition_api_and_sync.py`, `e2e/nutrition-drafts.spec.js`.

### Requirement: Shopping list of the draft meals
The system SHALL list the products of the draft meals of today to today + 7 (#4933): one row per product and unit with its total over every draft's components, the whole packages where its package size is known, and the drafts it stands in; the rest is listed as text. A check mark SHALL hold only while its row's total is unchanged. The MCP pack `shopping` serves the list read-only.

#### Scenario: Two drafts of one product
- **WHEN** drafts of 300 g and 250 g of a product with a 450 g package are planned for today and tomorrow
- **THEN** one row shows 550 g and 2 packages from 2 drafts; checking it keeps it checked until another draft changes the total, then it is open again.

Evidence: `backend/nutrition/shopping_list.py`; `tests/test_nutrition_shopping_list.py`, `e2e/nutrition-drafts.spec.js`.

### Requirement: Correction and meal-extension semantics
A correction SHALL accept only meal date, time, time knowledge, meal type, description, kcal, macros (and their aliases), `food_ingredients`, `components` and `packaging_label`, SHALL keep the stored source, and SHALL mark hand-edited nutrients with the basis `manual_correction`. Adding a product to a meal SHALL keep the earlier values as the first component.

#### Scenario: Unsupported field
- **WHEN** a correction names any other field or is empty
- **THEN** it fails with 400 "Korrektur muss mindestens ein gültiges Ernährungsfeld enthalten."

#### Scenario: Meal that was not a composite
- **WHEN** a product is added to a single-source meal
- **THEN** the meal becomes a composite whose first component carries the earlier nutrients and basis, with kind `estimate` for Coach, photo or voice entries and `manual` otherwise, and the amount and unit of its basis or 1 `portion`.

#### Scenario: Limits
- **WHEN** the meal already has 20 components
- **THEN** the addition fails with 400; otherwise the description gains " + {product name}" and stays within 500 characters, cutting the older text first.

#### Scenario: Product used for a new meal
- **WHEN** the athlete uses a product and chooses "Neues Frühstück", "Neues Mittagessen", "Neues Abendessen" or "Neuer Snack" (the default)
- **THEN** a new entry is posted with the type `breakfast`, `lunch`, `dinner` or `snack`, its time is the dialog's "Uhrzeit" (prefilled with now in the profile's time zone when the diary shows today, empty for another day, shown only for a new meal, sent as `meal_time` online and in the outbox, the chosen type unchanged by it; emptied, the server's type-default rules give it), and the receipt and the outbox label name the meal ("als Frühstück erfasst"); the day's existing meals follow in the choice, and a queued entry that is edited keeps its stored type.

Evidence: `backend/nutrition/diary.py::NutritionDiaryService.correct_meal`, `backend/nutrition/diary.py::NutritionDiaryService._apply_meal_correction`, `backend/nutrition/diary.py::NutritionDiaryService.add_product_to_meal`, `backend/nutrition/meal_components.py::wrapped_component`, `backend/nutrition/diary.py::NutritionDiaryService._extended_description`; `tests/test_nutrition_favorites_and_meal_additions.py::test_an_estimated_meal_keeps_its_values_as_the_first_component`, `tests/test_nutrition_favorites_and_meal_additions.py::test_description_keeps_the_newest_product_within_the_limit`, `tests/test_nutrition_favorites_and_meal_additions.py::test_wrapped_meal_keeps_sugar_and_salt_totals`, `tests/test_nutrition.py::test_database_values_override_model_values_and_provenance_survives_corrections`.

### Requirement: Diary and history view states
The client SHALL show the nutrition area as Tagebuch, Verlauf, Körper and Produkte. The diary SHALL offer a date field that names its weekday ("Heute · Montag" for today) with previous, next and "Heute", show a cached copy of the requested view at once, and let the athlete delete a meal directly at once, with a "Rückgängig" receipt. The history SHALL switch between 4 weeks, 3 months and 6 months, draw one card layout with the period in every title row, and state the coverage of every figure.

#### Scenario: Empty day
- **WHEN** a day has no entries
- **THEN** no total tiles show and "Noch keine Mahlzeiten erfasst." reads below the energy cards, where the meal list would be, with "+ Mahlzeit" under it as under a day's meals (#4304)

#### Scenario: Future day
- **WHEN** the diary shows a day after today that has no entries
- **THEN** no total tiles show and "Dieser Tag liegt in der Zukunft." reads below the energy cards, with no button

#### Scenario: Sugar and salt line
- **WHEN** a day with entries shows its totals
- **THEN** Zucker, Ballaststoffe, Salz and Gesättigte Fettsäuren read as one full-width line under the calorie and macro tiles ("Zucker 37,5 g · Salz 2,0 g · Gesättigte Fettsäuren 12,0 g"), each value keeps its own "nicht erfasst", and "nur erfasste Einträge" shows on the right when a value is a partial sum; the date toolbar's buttons end at the date field's bottom edge, or share one row below the day name on a narrow screen

#### Scenario: Failed load
- **WHEN** a day cannot be loaded and no cached copy exists
- **THEN** the requested date stays in the field and one error with "Erneut laden" is shown; with a cached copy the status reads "Gespeicherter Stand. Aktualisierung fehlgeschlagen: …".

#### Scenario: Balance label
- **WHEN** the history is rendered
- **THEN** the balance tile is named "Kaloriendefizit", "Kalorienüberschuss" or "Ausgeglichene Bilanz", or "Erfasste Teilbilanz" when fewer days than the period are paired.

#### Scenario: Twelve weeks
- **WHEN** 84 days are shown
- **THEN** the chart has one row per calendar week (the first and the last partial) under the heads "Woche", "Aufnahme · Verbrauch" and "Bilanz", each reading "Woche ab dd.mm." (the week that holds today "Diese Woche") with weekly averages of intake and expenditure and "{n} von {days of that week} Tagen", and consecutive rows without data collapse into one "keine Daten" row, in the chart and in the day table (#3930).

Detailed contract: a meal card shows time and meal label (the label alone when the time is unknown), description, values, and a source line unless the entry is a locally stored manual entry; synced entries show "Synchronisiert". The expenditure section shows "Tagesverbrauch", "Aktivkalorien" and "Grundumsatz"; a current measurement has no status line and "Tagesverbrauch" carries a source chip with the provider's short label ("Garmin"); otherwise the status line names the source and the freshness ("Veraltet", "Verzögert", else "Aktualität unbekannt") and, for the running day, "Vorläufig, da der Tag noch läuft", or says that no Garmin data exists for the day; its date line reads "Sync: …" or else "Abgerufen: …". For today "Prognose Tagesverbrauch" carries an estimate chip and a tooltip naming the resting reference day.

Evidence: `public/nutrition.js::renderNutritionDay`, `public/nutrition.js::showNutritionDayLoadError`, `public/nutrition.js::loadNutrition`, `public/nutrition.js::nutritionCard`, `public/nutrition.js::deleteNutritionEntry`, `public/nutrition.js::renderNutritionExpenditure`, `public/nutrition.js::renderNutritionWeek`, `public/nutrition.js::nutritionChartDays`; `e2e/nutrition-diary-undo.spec.js::@responsive diary shows decimal commas and offers undo and delete for back-filled meals`, `e2e/nutrition.spec.js::@responsive a failed diary load keeps the requested date, shows one error and retries the day`, `e2e/nutrition-week.spec.js::@responsive nutrition history switches between 14 days and 12 weeks`, `e2e/nutrition-expenditure.spec.js::@responsive nutrition diary presents Garmin energy expenditure and unavailable states`.
