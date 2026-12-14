# Coach tool execution coverage

This matrix covers every tool the MCP server offers to a writing or reading
credential. It measures execution through the MCP dispatch (`McpCoachSurface`
and the Coach's write path under the MCP authority), not the accuracy of a
client model's interpretation.

`tests/test_coach_tool_coverage.py` scripts the tool calls an MCP client makes
and runs them against disposable athlete state. Successful scenarios run the real
scope check, request validator, write gate, dispatcher, local persistence and
receipt logic. Provider network access is blocked; provider refresh results are
simulated, and queued jobs are inspected without starting a provider worker. No
live account or previous installation is used.

## Enforced coverage matrix

The `covers` decorator checks that every declared case actually produced a
successful tool result during that test. A catalog test compares the matrix to
the MCP scopes (`tool_specs.MCP_SCOPES`), so a newly offered tool needs an
executable success case. Multi-action tools also have explicitly required
variants; a variant the MCP authority denies (a product action other than
favourite, a full resync) has a denial test instead of a success case. Each scenario checks returned data, durable state or the provider
boundary, not just the success flag.

All test names below refer to `tests/test_coach_tool_coverage.py`. The table is
generated from the `covers` declarations; regenerate it with
`python tests/test_coach_tool_coverage.py --write`.

<!-- BEGIN GENERATED TOOL TABLE -->
| Tool | Successful variants | Scenario tests |
| --- | --- | --- |
| `apply_week_template` | `success` | `test_the_coach_copies_a_day_into_drafts_and_plans_a_week_template` |
| `calculate_food_nutrition` | `success` | `test_food_database_read_tools_calculate_without_writing` |
| `check_meal_plan` | `success` | `test_a_proposed_day_is_checked_without_a_write` |
| `copy_meals_as_drafts` | `success` | `test_the_coach_copies_a_day_into_drafts_and_plans_a_week_template` |
| `delete_nutrition_entry` | `success` | `test_nutrition_entries_can_be_saved_read_and_deleted` |
| `delete_nutrition_template` | `success` | `test_saved_meals_run_through_authorized_coach_and_receipts` |
| `fill_nutrition_product_gaps` | `success` | `test_incomplete_products_are_listed_and_filled_by_authorized_coach_turn` |
| `get_sync_job` | `success` | `test_provider_reads_and_job_status_use_correct_provider` |
| `list_change_history` | `success` | `test_read_tools_return_seeded_objects_without_mutating_them` |
| `list_incomplete_nutrition_products` | `success` | `test_incomplete_products_are_listed_and_filled_by_authorized_coach_turn`, `test_read_tools_return_seeded_objects_without_mutating_them` |
| `log_nutrition_template` | `success` | `test_saved_meals_run_through_authorized_coach_and_receipts` |
| `lookup_food` | `success` | `test_food_database_read_tools_calculate_without_writing` |
| `manage_nutrition_products` | `favorite` | `test_mcp_marks_favorites_and_leaves_the_other_product_actions_to_the_app` |
| `read_coach_context` | `success` | `test_read_tools_return_seeded_objects_without_mutating_them` |
| `read_nutrition` | `success` | `test_nutrition_entries_can_be_saved_read_and_deleted` |
| `read_profile` | `success` | `test_permanent_profile_acceptance_reads_and_preserves_existing_facts` |
| `save_body_entry` | `success` | `test_the_coach_records_weight_and_body_fat_in_koerper` |
| `save_nutrition_entry` | `success` | `test_a_draft_meal_counts_only_once_the_coach_marks_it_eaten`, `test_nutrition_entries_can_be_saved_read_and_deleted` |
| `save_nutrition_product` | `success` | `test_confirmed_product_is_saved_locally_through_authorized_coach_receipt` |
| `save_nutrition_template` | `success` | `test_saved_meals_run_through_authorized_coach_and_receipts` |
| `save_pot_cook` | `success` | `test_the_coach_records_that_a_saved_pot_was_cooked_with_its_scope` |
| `save_race_fuelling_plan` | `success` | `test_the_coach_saves_a_race_fuelling_plan_with_its_scope` |
| `save_session_tolerance` | `success` | `test_the_coach_marks_the_gut_tolerance_of_a_session_with_its_scope` |
| `save_skinfolds` | `success` | `test_the_coach_records_skinfolds_with_the_dialogs_garmin_write` |
| `save_week_template` | `success` | `test_the_coach_copies_a_day_into_drafts_and_plans_a_week_template` |
| `set_diary_day_mark` | `success` | `test_the_coach_marks_a_diary_day_for_the_energy_model_and_clears_it` |
| `start_provider_refresh` | `garmin` | `test_provider_reads_and_job_status_use_correct_provider` |
| `undo_training_change` | `success` | `test_a_credential_undoes_its_own_change_after_a_bound_preview` |
| `update_nutrition_entry` | `success` | `test_a_draft_meal_counts_only_once_the_coach_marks_it_eaten`, `test_nutrition_correction_preserves_fields` |
| `update_profile` | `success` | `test_permanent_profile_acceptance_reads_and_preserves_existing_facts` |
<!-- END GENERATED TOOL TABLE -->

## Failure coverage

- **Every write tool carrying `_request`:** `test_every_mutating_tool_rejects_a_call_without_a_request_and_has_no_effect` compares the affected athlete tables before and after a call without provenance.
- **Invalid values, missing references, atomic rejection:** `test_invalid_arguments_and_missing_objects_do_not_partially_write` covers the tool-specific cases, including a template batch whose first valid item rolls back when a later item fails.
- **Permanent facts:** `test_permanent_profile_acceptance_reads_and_preserves_existing_facts` reads the profile and appends information without losing existing fields.
- **Undo:** `test_a_credential_undoes_its_own_change_after_a_bound_preview` returns a bound preview first and applies only the confirmed one.
- **No remote training writes:** `test_no_coach_tool_sends_nutrition_to_intervals` and `test_the_tools_of_the_removed_chat_are_gone` keep the removed tools and Intervals.icu writes out of the surface (#4866).

## What this does not prove

The model calls, parameters and authorization metadata are scripted. These tests
do not prove that a real model understands a paraphrase, notices a negation, asks
the right clarification, or chooses the right tool. There is no measured natural-
language success percentage. Full coverage here means every currently exposed
tool has a successful execution scenario and the documented variants/boundaries
are tested, not exhaustive coverage of all possible arguments or conversations.

A separate, explicitly authorized model evaluation with synthetic athlete data,
simulated provider effects, multiple phrasings and repeated runs per model remains
future work. Ordinary tests must continue to mock external services.

## Running the checks

```powershell
python -m unittest discover -s tests -p test_coach_tool_coverage.py -v
python -m unittest discover -s tests -v
python -m compileall -q server.py backend tests
```

The repository's standard discovery and CI sharding include the module. The
shared `DialogueHarness` (`tests/dialogue_harness.py`) is not a `TestCase`, so
reusing it does not duplicate tests.

## Validation results

- `python -m unittest tests.test_coach_tool_coverage` passes. The module covers
  declared successful tool variants for every tool in `TOOL_SPECS`,
  invalid-argument/reference cases and missing-provenance checks for every write
  tool carrying `_request`.
- These are execution and conversation tests, not live language-model
  evaluations.
