# Coach tool execution coverage

This matrix covers every tool the MCP server offers to a writing or reading
credential. It measures execution through the MCP dispatch (`McpCoachSurface`
and the Coach's write path under the MCP authority), not the accuracy of a
client model's interpretation.

`tests/test_coach_tool_coverage.py` scripts the tool calls an MCP client makes
and runs them against disposable athlete state. Successful scenarios run the real
scope check, request validator, write gate, dispatcher, local persistence and
receipt logic. Provider network access is blocked; provider refresh/illness-sync
results are simulated, and queued jobs are inspected without starting a provider
worker. No live account or previous installation is used.

## Enforced coverage matrix

The `covers` decorator checks that every declared case actually produced a
successful tool result during that test. A catalog test compares the matrix to
the MCP scopes (`tool_specs.MCP_SCOPES`), so a newly offered tool needs an
executable success case. Multi-action tools also have explicitly required
variants; a variant the MCP authority denies (the archive of a unit, a hard
delete, a replace, a sweep sync, a full resync) has a denial test instead of a
success case. Each scenario checks returned data, durable state or the provider
boundary, not just the success flag.

All test names below refer to `tests/test_coach_tool_coverage.py`. The table is
generated from the `covers` declarations; regenerate it with
`python tests/test_coach_tool_coverage.py --write`.

<!-- BEGIN GENERATED TOOL TABLE -->
| Tool | Successful variants | Scenario tests |
| --- | --- | --- |
| `calculate_food_nutrition` | `success` | `test_food_database_read_tools_calculate_without_writing` |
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
| `save_nutrition_entry` | `success` | `test_nutrition_entries_can_be_saved_read_and_deleted` |
| `save_nutrition_product` | `success` | `test_confirmed_product_is_saved_locally_through_authorized_coach_receipt` |
| `save_nutrition_template` | `success` | `test_saved_meals_run_through_authorized_coach_and_receipts` |
| `save_skinfolds` | `success` | `test_the_coach_records_skinfolds_with_the_dialogs_garmin_write` |
| `start_provider_refresh` | `garmin` | `test_provider_reads_and_job_status_use_correct_provider` |
| `undo_training_change` | `success` | `test_a_credential_undoes_its_own_change_after_a_bound_preview` |
| `update_nutrition_entry` | `success` | `test_nutrition_correction_preserves_fields` |
| `update_profile` | `success` | `test_permanent_profile_acceptance_reads_and_preserves_existing_facts` |
<!-- END GENERATED TOOL TABLE -->

`get_activity_details` returns a recognised route as `route` with `label`,
`repeat_index`, `repeat_count`, `route_id` and `history`. `history` lists the
session's own visit and up to five visits of its sport before it, newest first. Each visit has
`activity_id`, `date`, `sport`, `moving_duration_s`, `distance_m`, `avg_hr`,
`avg_speed_mps` and the activity weather's `temperature_c`. A missing value is
null, and a ride with power has no speeds. The block never holds a coordinate or
cell. `test_the_route_history_is_this_visit_and_the_five_before_it` and
`test_a_ride_reaches_the_coach_in_the_athletes_signal_order` in
`tests/test_coach_activity_read_tools.py` cover it (#3763).

## Failure and conversation coverage

- **Every write tool carrying `_request`:** `test_every_mutating_tool_rejects_missing_user_authorization_without_effect` drives the real chat loop with missing provenance and compares all affected athlete tables before/after. Clarification and cancellation have their distinct dialogue-only contracts.
- **Invalid values, missing references, atomic rejection:** `test_invalid_arguments_and_missing_objects_do_not_partially_write` covers the tool-specific cases, including a template batch whose first valid item must roll back when a later item fails. Parameterless operations use authorization checks rather than invented invalid-field cases.
- **Wrong scope, stale profile fields, hashes and revisions:** the existing `test_coach_dialogue.py` regressions remain active, including `test_different_target_id_cannot_escape_action_scope`, `test_profile_patch_conflict_is_atomic_and_can_be_repaired`, `test_selected_sync_validates_hash_before_changing_state`, `test_failed_local_step_blocks_following_all_pending_push` and `test_stale_hash_rolls_back_whole_patch`.
- **Plan correction and explicit follow-up sync:** `test_friday_correction_retry_and_sync_keep_sunday_unchanged` replaces Friday strength with an easy run, rejects an obsolete revision, rereads current state, applies once despite repeated calls/replayed turns, preserves Sunday, and queues only the selected unit on a later sync request.
- **Short follow-up:** `test_short_answer_completes_persisted_clarification_after_an_intervening_read` resolves "Die zweite." against a saved clarification and preserves the unselected unit.
- **Permanent facts:** `test_permanent_profile_acceptance_reads_and_preserves_existing_facts` accepts a visible proposal, reads the profile and appends information without losing existing fields or queuing remote writes.
- **Advice, negation and cancellation:** scripted advice/negation leaves athlete state unchanged; cancellation clears only the pending request. Assistant/nonexistent message IDs cannot supply user provenance.
- **Adaptive approval:** self-approval in the preview-generating turn is rejected; a later acceptance applies local changes, while illness sync additionally requires explicit Intervals authorization. A stale preview preserves an intervening workout edit.
- **Read-only previews:** undo returns a bound preview without applying it (`test_undo_is_a_bound_preview_until_explicit_confirmation`). Existing API tests cover the separate explicit confirmation/execution paths.

## Defect found by the new conversation scenario

Changing a planned unit's sport updated only its `type` projection. Normalization
then restored the unchanged canonical `sport`, so a requested run could remain
strength training despite a successful receipt. The update now changes canonical
`sport`; normalization derives the matching provider `type`. Tests cover both
exposed input fields, preserve unit identity, and keep the change local.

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
shared `DialogueHarness` (`tests/test_coach_dialogue.py`) is not a `TestCase`, so
reusing it does not duplicate the dialogue tests.

## Validation results

- `python -m unittest tests.test_coach_tool_coverage` passes. The module covers
  declared successful tool variants for every tool in `TOOL_SPECS`,
  invalid-argument/reference cases and missing-provenance checks for every write
  tool carrying `_request`.
- These are execution and conversation tests, not live language-model
  evaluations.
