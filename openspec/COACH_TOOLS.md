# Coach tool to specification requirement map

One row per Coach tool. The table is generated from the tool specs
(`backend/coach/tool_specs.py`: owner, effect, gate domain and the requirements
each tool serves), the capability catalog (`backend/coach/capabilities.py`:
surface) and the `covers` declarations of `tests/test_coach_tool_coverage.py`
(scenario tests). A test fails when a referenced requirement no longer exists in
`openspec/specs`. Regenerate the table with
`python tests/test_coach_tool_coverage.py --write`.

The owner is the Coach tool service the dispatch calls; it may delegate further.
Every row also inherits CA1 catalog ownership and, where they apply, the CA2,
CA7 and CA8 execution boundaries. Schemas come from
`backend/coach/tool_schemas.py:build_structured_tool_schemas` and
`backend/coach/tool_registry.py:build_tool_contracts`; dispatch runs through
`backend/coach/tool_execution_service.py` and `backend/coach/tool_dispatch.py`.
Every tool has an MCP scope and an executable scenario in the coverage matrix; the
tools of the removed chat that no scope offered are deleted (#4404).
Nutrition tools are mapped here for Coach authority only; food, diary and
product semantics belong to the nutrition capability specs, and provider payload
and repair details remain with the provider capabilities.

<!-- BEGIN GENERATED TOOL TABLE -->
| Tool | Surface / effect | Gate domain | Owner | Requirements | Scenario tests |
| --- | --- | --- | --- | --- | --- |
| `apply_week_template` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA6 Meal and product definitions are saved directly`; `nutrition-diary-and-targets / Week templates` | `test_the_coach_copies_a_day_into_drafts_and_plans_a_week_template` |
| `calculate_food_nutrition` | canonical_and_dialogue / read | read | CoachReadToolService | `coach-tool-authority / CA1 Complete owned tool capability catalog`; `coach-tool-authority / CA2 Exact effect scope of a write call` | `test_food_database_read_tools_calculate_without_writing` |
| `check_meal_plan` | canonical_and_dialogue / read | read | CoachReadToolService | `nutrition-diary-and-targets / The check of a proposed meal day`; `coach-tool-authority / CA1 Complete owned tool capability catalog` | `test_a_proposed_day_is_checked_without_a_write` |
| `copy_meals_as_drafts` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA6 Meal and product definitions are saved directly`; `nutrition-diary-and-targets / Copy meals into drafts` | `test_the_coach_copies_a_day_into_drafts_and_plans_a_week_template` |
| `delete_nutrition_entry` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA2 Exact effect scope of a write call`; `coach-tool-authority / CA4 Named removing pairs and bulk kinds` | `test_nutrition_entries_can_be_saved_read_and_deleted` |
| `delete_nutrition_template` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA2 Exact effect scope of a write call`; `coach-tool-authority / CA4 Named removing pairs and bulk kinds` | `test_saved_meals_run_through_authorized_coach_and_receipts` |
| `fill_nutrition_product_gaps` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `food-catalog-and-meal-library / Coach fills empty product fields`; `coach-tool-authority / Tool-specific bulk threshold`; `coach-tool-authority / CA4 Named removing pairs and bulk kinds` | `test_incomplete_products_are_listed_and_filled_by_authorized_coach_turn` |
| `get_sync_job` | canonical_and_dialogue / read | read | CoachSyncToolService | `coach-context-and-provenance / CP6 Explicit provider refresh and current results` | `test_provider_reads_and_job_status_use_correct_provider` |
| `list_change_history` | canonical_and_dialogue / read | read | CoachReadToolService | `change-history-and-undo / HU2 Retention and private public history` | `test_read_tools_return_seeded_objects_without_mutating_them` |
| `list_incomplete_nutrition_products` | canonical_and_dialogue / read | read | CoachReadToolService | `food-catalog-and-meal-library / Coach fills empty product fields`; `food-catalog-and-meal-library / Read-only product audit`; `coach-tool-authority / CA1 Complete owned tool capability catalog` | `test_incomplete_products_are_listed_and_filled_by_authorized_coach_turn`, `test_read_tools_return_seeded_objects_without_mutating_them` |
| `log_nutrition_template` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA2 Exact effect scope of a write call`; `coach-tool-authority / CA9 Truthful durable receipts and supported undo` | `test_saved_meals_run_through_authorized_coach_and_receipts` |
| `lookup_food` | canonical_and_dialogue / read | read | CoachReadToolService | `coach-tool-authority / CA1 Complete owned tool capability catalog`; `coach-context-and-provenance / CP8 External text is evidence only` | `test_food_database_read_tools_calculate_without_writing` |
| `manage_nutrition_products` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `food-catalog-and-meal-library / Coach product management`; `coach-tool-authority / CA4 Named removing pairs and bulk kinds` | `test_mcp_marks_favorites_and_leaves_the_other_product_actions_to_the_app` |
| `read_coach_context` | canonical_and_dialogue / read | read | CoachReadToolService | `coach-context-and-provenance / CP4 On-demand context reads` | `test_read_tools_return_seeded_objects_without_mutating_them` |
| `read_nutrition` | canonical_and_dialogue / read | read | CoachReadToolService | `coach-tool-authority / CA1 Complete owned tool capability catalog`; `coach-tool-authority / CA2 Exact effect scope of a write call` | `test_nutrition_entries_can_be_saved_read_and_deleted` |
| `read_profile` | canonical_and_dialogue / read | read | CoachReadToolService | `athlete-profile-and-checkins / AP1 Normalized durable profile and athlete-local dates`; `athlete-profile-and-checkins / AP2 Partial profile edits and optimistic Coach conflicts` | `test_permanent_profile_acceptance_reads_and_preserves_existing_facts` |
| `save_body_entry` | canonical_and_dialogue / local_write | body | CoachAthleteRecordToolService | `athlete-profile-and-checkins / Coach body entries` | `test_the_coach_records_weight_and_body_fat_in_koerper` |
| `save_nutrition_entry` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA2 Exact effect scope of a write call`; `coach-tool-authority / CA3 Direct local writes under the credential's scope`; `coach-tool-authority / CA9 Truthful durable receipts and supported undo` | `test_a_draft_meal_counts_only_once_the_coach_marks_it_eaten`, `test_nutrition_entries_can_be_saved_read_and_deleted` |
| `save_nutrition_product` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA6 Meal and product definitions are saved directly`; `coach-tool-authority / CA10 Validated repair dependencies` | `test_confirmed_product_is_saved_locally_through_authorized_coach_receipt` |
| `save_nutrition_template` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA6 Meal and product definitions are saved directly`; `coach-tool-authority / CA10 Validated repair dependencies` | `test_saved_meals_run_through_authorized_coach_and_receipts` |
| `save_pot_cook` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA6 Meal and product definitions are saved directly`; `nutrition-diary-and-targets / Pot remainders` | `test_the_coach_records_that_a_saved_pot_was_cooked_with_its_scope` |
| `save_race_fuelling_plan` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA6 Meal and product definitions are saved directly`; `nutrition-diary-and-targets / Race fuelling plan` | `test_the_coach_saves_a_race_fuelling_plan_with_its_scope` |
| `save_session_tolerance` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA6 Meal and product definitions are saved directly`; `nutrition-diary-and-targets / Gut tolerance per session` | `test_the_coach_marks_the_gut_tolerance_of_a_session_with_its_scope` |
| `save_skinfolds` | canonical_and_dialogue / local_write | body | CoachAthleteRecordToolService | `athlete-profile-and-checkins / Coach body entries` | `test_the_coach_records_skinfolds_with_the_dialogs_garmin_write` |
| `save_week_template` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA6 Meal and product definitions are saved directly`; `nutrition-diary-and-targets / Week templates` | `test_the_coach_copies_a_day_into_drafts_and_plans_a_week_template` |
| `set_diary_day_mark` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA6 Meal and product definitions are saved directly`; `nutrition-diary-and-targets / Diary day mark` | `test_the_coach_marks_a_diary_day_for_the_energy_model_and_clears_it` |
| `start_provider_refresh` | canonical_and_dialogue / provider_read_job | ungated | CoachSyncToolService | `coach-context-and-provenance / CP6 Explicit provider refresh and current results` | `test_provider_reads_and_job_status_use_correct_provider` |
| `undo_training_change` | canonical_and_dialogue / local_write | undo | CoachUndoToolService | `change-history-and-undo / HU3 Read-only undo previews bound to current state`; `change-history-and-undo / HU4 Atomic hash-checked domain restore`; `change-history-and-undo / HU6 Scoped Coach undo` | `test_a_credential_undoes_its_own_change_after_a_bound_preview` |
| `update_nutrition_entry` | canonical_and_dialogue / local_write | nutrition | CoachAthleteRecordToolService | `coach-tool-authority / CA2 Exact effect scope of a write call`; `coach-tool-authority / CA3 Direct local writes under the credential's scope` | `test_a_draft_meal_counts_only_once_the_coach_marks_it_eaten`, `test_nutrition_correction_preserves_fields` |
| `update_profile` | canonical_and_dialogue / local_write | profile | CoachProfileUpdateService | `athlete-profile-and-checkins / AP2 Partial profile edits and optimistic Coach conflicts` | `test_permanent_profile_acceptance_reads_and_preserves_existing_facts` |
<!-- END GENERATED TOOL TABLE -->

## Tool contracts

Per tool: the parameters the model receives (`*` required; dotted paths for
nested fields, `[]` for list items), from the schemas of
`backend/coach/tool_schemas.py` and `backend/coach/authorization.py`, and the
gate facts, receipt label, proposal card and turn undo from
`backend/coach/tool_specs.py` and `backend/coach/change_receipts.py`. A tool
`fully tracked by change history` writes only change-history records, so a
turn made only of such tools, each with a recorded change, can be undone as a
whole. The checks the request validator runs
beyond the schema are specified in `coach-tool-authority`. Generated by
`python tests/test_coach_tool_coverage.py --write`.

<!-- BEGIN GENERATED TOOL CONTRACTS -->
### `_request` envelope

Every dialogue tool marked `_request`* below requires this object:

- `summary`* (string; ≤2000 chars)
- `source_message_ids`* (array of integer; ≥1 items; ≤24 items)
- `target`* (string; one of `"local"`, `"garmin"`)
- `scope`* (array of string; ≤400 items)
- `period`* (object/null)
- `period.start`* (string)
- `period.end`* (string)
- `constraints`* (array of string; ≤24 items)
- `remote_write`* (boolean)
- `sync_scope`* (string/null; one of `"created"`, `"selected"`, `"all_pending"`, `null`)

### `apply_week_template`

effect `local_write`; gate domain `nutrition`; bulk from 1 records; receipt „Wochenvorlage als Entwürfe geplant“; proposal card „Wochenvorlage planen“; fully tracked by change history.

- `kind` (string; one of `"build"`, `"recovery"`, `"taper"`)
- `start_date` (string; date)
- `days` (array of integer; ≥1 items; ≤7 items; unique items; each ≥1; each ≤7)
- `_request`* (the envelope above)

### `calculate_food_nutrition`

effect `read`; may call the food database.

- `ingredients` (array; ≥1 items; ≤20 items)
- `ingredients[].food_id`* (string)
- `ingredients[].amount`* (number; >0; ≤5000)
- `ingredients[].unit`* (string; one of `"g"`, `"ml"`)
- `components` (array; ≥1 items; ≤20 items)
- `components[](kind=local_product).kind`* (string; one of `"local_product"`)
- `components[](kind=local_product).product_id`* (string)
- `components[](kind=local_product).amount`* (number; >0; ≤10000)
- `components[](kind=local_product).unit`* (string; one of `"g"`, `"ml"`, `"portion"`, `"package"`)
- `components[](kind=database).kind`* (string; one of `"database"`)
- `components[](kind=database).food_id`* (string)
- `components[](kind=database).amount`* (number; >0; ≤10000)
- `components[](kind=database).unit`* (string; one of `"g"`, `"ml"`)
- `components[](kind=estimate|packaging_label|manual).kind`* (string; one of `"estimate"`, `"packaging_label"`, `"manual"`)
- `components[](kind=estimate|packaging_label|manual).name`* (string; ≥1 chars; ≤200 chars)
- `components[](kind=estimate|packaging_label|manual).amount`* (number; >0; ≤10000)
- `components[](kind=estimate|packaging_label|manual).unit`* (string; one of `"g"`, `"ml"`, `"portion"`)
- `components[](kind=estimate|packaging_label|manual).kcal`* (number; ≥0; ≤10000)
- `components[](kind=estimate|packaging_label|manual).carbs_g`* (number/null; ≥0; ≤1000)
- `components[](kind=estimate|packaging_label|manual).protein_g`* (number/null; ≥0; ≤1000)
- `components[](kind=estimate|packaging_label|manual).fat_g`* (number/null; ≥0; ≤1000)
- `product_id` (string)
- `amount` (number; >0; ≤10000)
- `unit` (string; one of `"g"`, `"ml"`, `"portion"`, `"package"`)

### `check_meal_plan`

effect `read`.

- `date` (string)
- `items` (array; ≥1 items; ≤30 items)
- `items[].time` (string; pattern `^\d{2}:\d{2}$`)
- `items[].meal_type` (string; one of `"breakfast"`, `"lunch"`, `"dinner"`, `"snack"`, `"pre_session"`, `"during_session"`)
- `items[].product_id` (string)
- `items[].amount` (number; >0)
- `items[].unit` (string; one of `"g"`, `"ml"`, `"portion"`, `"package"`)
- `items[].template_id` (string)
- `items[].food_id` (string)
- `items[].portions` (number; >0)
- `items[].cooked_g` (number; >0)
- `items[].name` (string; ≤120 chars)
- `items[].kcal` (number; ≥0)
- `items[].carbs_g` (number; ≥0)
- `items[].protein_g` (number; ≥0)
- `items[].fat_g` (number; ≥0)
- `items[].fiber_g` (number; ≥0)

### `copy_meals_as_drafts`

effect `local_write`; gate domain `nutrition`; bulk from 2 records; records counted from `ids`; receipt „Mahlzeiten als Entwurf kopiert“; proposal card „Mahlzeiten als Entwurf kopieren“; fully tracked by change history.

- `ids` (array of string; ≥1 items; ≤30 items; unique items; each ≥1 chars)
- `meal_date` (string; date)
- `_request`* (the envelope above)

### `delete_nutrition_entry`

effect `local_write`; gate domain `nutrition`; needs a confirmed delete request; receipt „Ernährungseintrag entfernt“; proposal card „Ernährungseintrag entfernen“; fully tracked by change history.

- `id` (string)
- `_request`* (the envelope above)

### `delete_nutrition_template`

effect `local_write`; gate domain `nutrition`; needs a confirmed delete request; receipt „Mahlzeitvorlage entfernt“; proposal card „Mahlzeitvorlage entfernen“; fully tracked by change history.

- `id` (string)
- `_request`* (the envelope above)

### `fill_nutrition_product_gaps`

effect `local_write`; gate domain `nutrition`; bulk from 2 records; records counted from `products`; receipt „Produktlücken gefüllt“; proposal card „Produktlücken füllen“; fully tracked by change history.

- `products` (array; ≥1 items; ≤25 items)
- `products[].id`* (string)
- `products[].values`* (object; ≥1 properties)
- `products[].values.kcal` (number; ≥0; ≤9000)
- `products[].values.carbs_g` (number; ≥0; ≤1000)
- `products[].values.protein_g` (number; ≥0; ≤1000)
- `products[].values.fat_g` (number; ≥0; ≤1000)
- `products[].values.sugar_g` (number; ≥0; ≤1000)
- `products[].values.fiber_g` (number; ≥0; ≤1000)
- `products[].values.salt_g` (number; ≥0; ≤1000)
- `products[].values.saturated_fat_g` (number; ≥0; ≤1000)
- `products[].origin`* (string; one of `"bls"`, `"manual"`, `"open_food_facts"`, `"web"`, `"yazio"`)
- `products[].source_url` (string; ≤500 chars)
- `products[].source_urls` (object)
- `products[].source_urls.kcal` (string; ≤500 chars)
- `products[].source_urls.carbs_g` (string; ≤500 chars)
- `products[].source_urls.protein_g` (string; ≤500 chars)
- `products[].source_urls.fat_g` (string; ≤500 chars)
- `products[].source_urls.sugar_g` (string; ≤500 chars)
- `products[].source_urls.fiber_g` (string; ≤500 chars)
- `products[].source_urls.salt_g` (string; ≤500 chars)
- `products[].source_urls.saturated_fat_g` (string; ≤500 chars)
- `_request`* (the envelope above)

### `get_sync_job`

effect `read`.

- `job_id` (string)

### `list_change_history`

effect `read`.

- `limit` (integer; ≥1; ≤500)

### `list_incomplete_nutrition_products`

effect `read`.

- `audit` (boolean)
- `saturated_fat` (boolean)
- `after` (string; ≥1 chars; ≤200 chars)

### `log_nutrition_template`

effect `local_write`; gate domain `nutrition`; receipt „Verzehr gespeichert“; proposal card „Verzehr erfassen“; fully tracked by change history.

- `id` (string)
- `portions` (number; >0; ≤20)
- `cooked_g` (number; >0)
- `meal_date` (string)
- `meal_time` (string)
- `volume_ml` (number; >0; ≤10000)
- `planned` (boolean)
- `_request`* (the envelope above)

### `lookup_food`

effect `read`; may call the food database.

- `query` (string; ≥2 chars; ≤120 chars)
- `queries` (array of string; ≥1 items; ≤20 items; each ≥2 chars; each ≤120 chars)
- `barcode` (string; pattern `^[0-9]{8,14}$`)
- `source` (string; one of `"bls"`, `"open_food_facts"`, `"yazio"`)

### `manage_nutrition_products`

effect `local_write`; gate domain `nutrition`; receipt „Produkte geändert“; proposal card „Produkte ändern“; not fully tracked (no turn undo).

- `payload` (object)
- `payload.action`* (string; one of `"favorite"`, `"archive"`, `"forget"`, `"cleanup_preview"`, `"cleanup"`)
- `payload.id` (string)
- `payload.favorite` (boolean)
- `payload.days` (integer; one of `30`, `90`, `180`, `365`)
- `_request`* (the envelope above)

### `read_coach_context`

effect `read`.

- `sections`* (array of string; ≥1 items; ≤5 items; each one of `"durable_profile"`, `"body"`, `"nutrition_products"`, `"mcp_changes"`, `"source_policy"`)

### `read_nutrition`

effect `read`.

- `energy` (boolean)
- `sessions` (boolean)
- `race` (boolean)
- `date` (string)
- `start` (string)
- `end` (string)

### `read_profile`

effect `read`.

- no parameters

### `save_body_entry`

effect `local_write`; gate domain `body`; receipt „Körperwert gespeichert“; proposal card „Körperwert speichern“; fully tracked by change history.

- `kind`* (string; one of `"weight"`, `"body_fat"`)
- `date`* (string; date)
- `value`* (number; ≥2; ≤300)
- `replace`* (boolean)
- `_request`* (the envelope above)

### `save_nutrition_entry`

effect `local_write`; gate domain `nutrition`; receipt „Ernährungseintrag gespeichert“; proposal card „Ernährungseintrag speichern“; fully tracked by change history.

- `payload` (object; exactly one of: with `components`, `description` without `kcal`, `carbs_g`, `protein_g`, `fat_g`, `food_ingredients`, `product_id`, `amount`, `unit` | without `components`)
- `payload.meal_date` (string)
- `payload.meal_time` (string)
- `payload.logged_time_known` (boolean)
- `payload.estimate_uncertain` (boolean)
- `payload.meal_type` (string; one of `"breakfast"`, `"lunch"`, `"dinner"`, `"snack"`, `"pre_session"`, `"during_session"`)
- `payload.session_id` (string/null)
- `payload.volume_ml` (number; >0; ≤10000)
- `payload.description` (string)
- `payload.kcal` (integer; ≥0; ≤10000)
- `payload.carbs_g` (number; ≥0; ≤1000)
- `payload.protein_g` (number; ≥0; ≤1000)
- `payload.fat_g` (number; ≥0; ≤1000)
- `payload.source` (string; one of `"voice"`, `"photo"`, `"manual"`, `"coach"`)
- `payload.packaging_label` (boolean)
- `payload.planned` (boolean)
- `payload.components` (array; ≥1 items; ≤20 items)
- `payload.components[](kind=local_product).kind`* (string; one of `"local_product"`)
- `payload.components[](kind=local_product).product_id`* (string)
- `payload.components[](kind=local_product).amount`* (number; >0; ≤10000)
- `payload.components[](kind=local_product).unit`* (string; one of `"g"`, `"ml"`, `"portion"`, `"package"`)
- `payload.components[](kind=database).kind`* (string; one of `"database"`)
- `payload.components[](kind=database).food_id`* (string)
- `payload.components[](kind=database).amount`* (number; >0; ≤10000)
- `payload.components[](kind=database).unit`* (string; one of `"g"`, `"ml"`)
- `payload.components[](kind=estimate|packaging_label|manual).kind`* (string; one of `"estimate"`, `"packaging_label"`, `"manual"`)
- `payload.components[](kind=estimate|packaging_label|manual).name`* (string; ≥1 chars; ≤200 chars)
- `payload.components[](kind=estimate|packaging_label|manual).amount`* (number; >0; ≤10000)
- `payload.components[](kind=estimate|packaging_label|manual).unit`* (string; one of `"g"`, `"ml"`, `"portion"`)
- `payload.components[](kind=estimate|packaging_label|manual).kcal`* (number; ≥0; ≤10000)
- `payload.components[](kind=estimate|packaging_label|manual).carbs_g`* (number/null; ≥0; ≤1000)
- `payload.components[](kind=estimate|packaging_label|manual).protein_g`* (number/null; ≥0; ≤1000)
- `payload.components[](kind=estimate|packaging_label|manual).fat_g`* (number/null; ≥0; ≤1000)
- `payload.food_ingredients` (array; ≥1 items; ≤20 items)
- `payload.food_ingredients[].food_id`* (string)
- `payload.food_ingredients[].amount`* (number; >0; ≤5000)
- `payload.food_ingredients[].unit`* (string; one of `"g"`, `"ml"`)
- `payload.product_id` (string)
- `payload.amount` (number; >0; ≤10000)
- `payload.unit` (string; one of `"g"`, `"ml"`, `"portion"`, `"package"`)
- `_request`* (the envelope above)

### `save_nutrition_product`

effect `local_write`; gate domain `nutrition`; may call the food database; receipt „Produkt lokal gespeichert“; proposal card „Produkt lokal speichern“; fully tracked by change history.

- `payload` (object)
- `payload.id` (string)
- `payload.barcode` (string/null)
- `payload.name`* (string; ≤200 chars)
- `payload.brand` (string; ≤120 chars)
- `payload.basis_amount`* (number; >0; ≤10000)
- `payload.basis_unit`* (string; one of `"g"`, `"ml"`, `"portion"`)
- `payload.kcal` (number/null; ≥0; ≤10000)
- `payload.carbs_g` (number/null; ≥0; ≤1000)
- `payload.protein_g` (number/null; ≥0; ≤1000)
- `payload.fat_g` (number/null; ≥0; ≤1000)
- `payload.sugar_g` (number/null; ≥0; ≤1000)
- `payload.fiber_g` (number/null; ≥0; ≤1000)
- `payload.salt_g` (number/null; ≥0; ≤1000)
- `payload.saturated_fat_g` (number/null; ≥0; ≤1000)
- `payload.source`* (string; one of `"packaging_label"`, `"manual"`, `"open_food_facts"`, `"yazio"`, `"bls"`, `"fddb_export"`)
- `payload.source_url` (string; ≤500 chars)
- `payload.external_id` (string; ≤200 chars)
- `payload.portion_amount` (number/null; >0; ≤10000)
- `payload.portion_unit` (string/null; one of `"g"`, `"ml"`, `null`)
- `payload.package_amount` (number/null; >0; ≤10000)
- `payload.package_unit` (string/null; one of `"g"`, `"ml"`, `null`)
- `payload.caffeine_mg` (number/null; ≥0; ≤1000)
- `_request`* (the envelope above)

### `save_nutrition_template`

effect `local_write`; gate domain `nutrition`; may call the food database; receipt „Mahlzeitvorlage gespeichert“; proposal card „Mahlzeitvorlage speichern“; fully tracked by change history.

- `payload` (object; needs one of `components`, `food_ingredients`, `kcal`, `id`)
- `payload.logged_time_known` (boolean)
- `payload.estimate_uncertain` (boolean)
- `payload.meal_type` (string; one of `"breakfast"`, `"lunch"`, `"dinner"`, `"snack"`, `"pre_session"`, `"during_session"`)
- `payload.session_id` (string/null)
- `payload.volume_ml` (number; >0; ≤10000)
- `payload.description`* (string)
- `payload.kcal` (integer; ≥0; ≤10000)
- `payload.carbs_g` (number; ≥0; ≤1000)
- `payload.protein_g` (number; ≥0; ≤1000)
- `payload.fat_g` (number; ≥0; ≤1000)
- `payload.source` (string; one of `"voice"`, `"photo"`, `"manual"`, `"coach"`)
- `payload.packaging_label` (boolean)
- `payload.planned` (boolean)
- `payload.components` (array; ≥1 items; ≤20 items)
- `payload.components[](kind=local_product).kind`* (string; one of `"local_product"`)
- `payload.components[](kind=local_product).product_id`* (string)
- `payload.components[](kind=local_product).amount`* (number; >0; ≤10000)
- `payload.components[](kind=local_product).unit`* (string; one of `"g"`, `"ml"`, `"portion"`, `"package"`)
- `payload.components[](kind=database).kind`* (string; one of `"database"`)
- `payload.components[](kind=database).food_id`* (string)
- `payload.components[](kind=database).amount`* (number; >0; ≤10000)
- `payload.components[](kind=database).unit`* (string; one of `"g"`, `"ml"`)
- `payload.components[](kind=estimate|packaging_label|manual).kind`* (string; one of `"estimate"`, `"packaging_label"`, `"manual"`)
- `payload.components[](kind=estimate|packaging_label|manual).name`* (string; ≥1 chars; ≤200 chars)
- `payload.components[](kind=estimate|packaging_label|manual).amount`* (number; >0; ≤10000)
- `payload.components[](kind=estimate|packaging_label|manual).unit`* (string; one of `"g"`, `"ml"`, `"portion"`)
- `payload.components[](kind=estimate|packaging_label|manual).kcal`* (number; ≥0; ≤10000)
- `payload.components[](kind=estimate|packaging_label|manual).carbs_g`* (number/null; ≥0; ≤1000)
- `payload.components[](kind=estimate|packaging_label|manual).protein_g`* (number/null; ≥0; ≤1000)
- `payload.components[](kind=estimate|packaging_label|manual).fat_g`* (number/null; ≥0; ≤1000)
- `payload.food_ingredients` (array; ≥1 items; ≤20 items)
- `payload.food_ingredients[].food_id`* (string)
- `payload.food_ingredients[].amount`* (number; >0; ≤5000)
- `payload.food_ingredients[].unit`* (string; one of `"g"`, `"ml"`)
- `payload.product_id` (string)
- `payload.amount` (number; >0; ≤10000)
- `payload.unit` (string; one of `"g"`, `"ml"`, `"portion"`, `"package"`)
- `payload.name`* (string; ≤120 chars)
- `payload.id` (string)
- `payload.cooked_weight_g` (number/null; >0; ≤50000)
- `_request`* (the envelope above)

### `save_pot_cook`

effect `local_write`; gate domain `nutrition`; receipt „Topf als gekocht gespeichert“; proposal card „Topf als gekocht speichern“; fully tracked by change history.

- `id` (string; ≥1 chars; ≤64 chars)
- `cooked_weight_g` (number; >0; ≤50000)
- `_request`* (the envelope above)

### `save_race_fuelling_plan`

effect `local_write`; gate domain `nutrition`; receipt „Verpflegungsplan gespeichert“; proposal card „Verpflegungsplan speichern“; fully tracked by change history.

- `race_date` (string; pattern `^\d{4}-\d{2}-\d{2}$`)
- `race_name` (string; ≥1 chars; ≤200 chars)
- `start_time` (string/null; pattern `^\d{2}:\d{2}$`)
- `duration_s` (number/null; >0; ≤86400)
- `target_carbs_g_per_h` (number/null; ≥0; ≤150)
- `items` (array; ≤60 items)
- `items[].minute`* (integer; ≥-300; ≤1440)
- `items[].product`* (string; ≥1 chars; ≤200 chars)
- `items[].product_id` (string/null)
- `items[].carbs_g` (number/null; ≥0; ≤500)
- `items[].volume_ml` (number/null; ≥0; ≤3000)
- `items[].sodium_mg` (number/null; ≥0; ≤5000)
- `_request`* (the envelope above)

### `save_session_tolerance`

effect `local_write`; gate domain `nutrition`; receipt „Verträglichkeit gespeichert“; proposal card „Verträglichkeit speichern“; fully tracked by change history.

- `garmin_activity_id` (string; ≥1 chars; ≤64 chars)
- `mark` (string; one of `"good"`, `"mild"`, `"stopped"`)
- `symptoms` (array of string; unique items; each one of `"nausea"`, `"stitch"`, `"bloating"`, `"diarrhoea"`, `"reflux"`)
- `_request`* (the envelope above)

### `save_skinfolds`

effect `local_write`; gate domain `body`; receipt „Hautfalten gespeichert“; proposal card „Hautfalten speichern“; not fully tracked (no turn undo).

- `date`* (string; date)
- `folds_mm`* (object)
- `folds_mm.chest` (number ≥2 ≤80 or array ≥1 items ≤3 items)
- `folds_mm.abdomen` (number ≥2 ≤80 or array ≥1 items ≤3 items)
- `folds_mm.thigh` (number ≥2 ≤80 or array ≥1 items ≤3 items)
- `folds_mm.triceps` (number ≥2 ≤80 or array ≥1 items ≤3 items)
- `folds_mm.suprailiac` (number ≥2 ≤80 or array ≥1 items ≤3 items)
- `replace`* (boolean)
- `_request`* (the envelope above)

### `save_week_template`

effect `local_write`; gate domain `nutrition`; receipt „Wochenvorlage gespeichert“; proposal card „Wochenvorlage speichern“; not fully tracked (no turn undo).

- `kind` (string; one of `"build"`, `"recovery"`, `"taper"`)
- `replace` (boolean)
- `_request`* (the envelope above)

### `set_diary_day_mark`

effect `local_write`; gate domain `nutrition`; receipt „Tageswertung gespeichert“; proposal card „Tageswertung speichern“; fully tracked by change history.

- `date` (string; date)
- `mark` (string/null; one of `"complete"`, `"exclude"`, `null`)
- `_request`* (the envelope above)

### `start_provider_refresh`

effect `provider_read_job`; receipt „Datenabruf beauftragt“; proposal card „Datenabruf starten“; not fully tracked (no turn undo).

- `days` (integer one of `-1` or integer ≥1 ≤365)
- `reason` (string)
- `full_resync` (boolean)
- `_request`* (the envelope above)

### `undo_training_change`

effect `local_write`; gate domain `undo`; receipt „Rückgängig-Vorschau vorbereitet“; proposal card „Rückgängig-Vorschau erstellen“; not fully tracked (no turn undo).

- `change_id` (string)
- `turn_id` (string; ≤120 chars)
- `apply` (boolean)
- `confirm` (string; ≤128 chars)
- `_request`* (the envelope above)

### `update_nutrition_entry`

effect `local_write`; gate domain `nutrition`; receipt „Ernährungseintrag korrigiert“; proposal card „Ernährungseintrag korrigieren“; fully tracked by change history.

- `id` (string)
- `eaten` (boolean)
- `changes` (object)
- `changes.meal_date` (string)
- `changes.logged_at` (string)
- `changes.meal_time` (string)
- `changes.logged_time_known` (boolean)
- `changes.estimate_uncertain` (boolean)
- `changes.meal_type` (string; one of `"breakfast"`, `"lunch"`, `"dinner"`, `"snack"`, `"pre_session"`, `"during_session"`)
- `changes.session_id` (string/null)
- `changes.volume_ml` (number/null; >0; ≤10000)
- `changes.description` (string)
- `changes.kcal` (integer; ≥0; ≤10000)
- `changes.carbs_g` (number/null; ≥0; ≤1000)
- `changes.protein_g` (number/null; ≥0; ≤1000)
- `changes.fat_g` (number/null; ≥0; ≤1000)
- `changes.packaging_label` (boolean)
- `changes.components` (array; ≥1 items; ≤20 items)
- `changes.components[](kind=local_product).kind`* (string; one of `"local_product"`)
- `changes.components[](kind=local_product).product_id`* (string)
- `changes.components[](kind=local_product).amount`* (number; >0; ≤10000)
- `changes.components[](kind=local_product).unit`* (string; one of `"g"`, `"ml"`, `"portion"`, `"package"`)
- `changes.components[](kind=database).kind`* (string; one of `"database"`)
- `changes.components[](kind=database).food_id`* (string)
- `changes.components[](kind=database).amount`* (number; >0; ≤10000)
- `changes.components[](kind=database).unit`* (string; one of `"g"`, `"ml"`)
- `changes.components[](kind=estimate|packaging_label|manual).kind`* (string; one of `"estimate"`, `"packaging_label"`, `"manual"`)
- `changes.components[](kind=estimate|packaging_label|manual).name`* (string; ≥1 chars; ≤200 chars)
- `changes.components[](kind=estimate|packaging_label|manual).amount`* (number; >0; ≤10000)
- `changes.components[](kind=estimate|packaging_label|manual).unit`* (string; one of `"g"`, `"ml"`, `"portion"`)
- `changes.components[](kind=estimate|packaging_label|manual).kcal`* (number; ≥0; ≤10000)
- `changes.components[](kind=estimate|packaging_label|manual).carbs_g`* (number/null; ≥0; ≤1000)
- `changes.components[](kind=estimate|packaging_label|manual).protein_g`* (number/null; ≥0; ≤1000)
- `changes.components[](kind=estimate|packaging_label|manual).fat_g`* (number/null; ≥0; ≤1000)
- `changes.food_ingredients` (array; ≥1 items; ≤20 items)
- `changes.food_ingredients[].food_id`* (string)
- `changes.food_ingredients[].amount`* (number; >0; ≤5000)
- `changes.food_ingredients[].unit`* (string; one of `"g"`, `"ml"`)
- `_request`* (the envelope above)

### `update_profile`

effect `local_write`; gate domain `profile`; receipt „Profil aktualisiert“; proposal card „Profil aktualisieren“; fully tracked by change history.

- `changes` (array; ≥0 items; ≤15 items)
- `changes[].field`* (string; one of `"name"`, `"goals"`, `"height_cm"`, `"sex"`, `"birth_year"`, `"coaching_style"`, `"timezone"`, `"sleep_target_hours"`, `"energy_goal"`, `"energy_goal_kcal"`, `"meals_training"`, `"snacks_training"`, `"meals_rest"`, `"snacks_rest"`, `"preferred_source_body"`)
- `changes[].expected_value`* (string; ≤4000 chars)
- `changes[].value`* (string; ≤4000 chars)
- `_request`* (the envelope above)
<!-- END GENERATED TOOL CONTRACTS -->
