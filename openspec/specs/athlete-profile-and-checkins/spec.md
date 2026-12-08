# athlete-profile-and-checkins Specification

## Purpose

Describe durable athlete facts, local-day subjective feedback, completed-activity feedback and explicit equipment records, including validation, partial updates, optimistic conflicts and local provenance.

## Requirements

### Requirement: AP1 Normalized durable profile and athlete-local dates
The system SHALL persist the known profile fields with normalized bounded text, validate explicit timezone changes, sleep targets and the training model, and use the saved athlete timezone for local-day behavior.

#### Scenario: Valid profile facts
- **WHEN** the athlete saves known facts, sport-specific preferences, the training model, constraints, measurements, coaching style or location
- **THEN** known values are trimmed and bounded to 4000 characters per field, unknown fields are ignored, and the normalized local profile is returned.

#### Scenario: Invalid timezone or sleep target
- **WHEN** an explicit save supplies an invalid IANA timezone, a nonfinite/out-of-range sleep target outside 4 through 12 hours, or a training model other than pyramidal, polarized, threshold or sweet_spot
- **THEN** the save is rejected before replacing the stored profile.

#### Scenario: Sex and preferred sources
- **WHEN** the athlete saves `sex` (male, female or empty) or a preferred source (Garmin or empty for automatic; only body has a control and an effect, the stored thresholds, HRV, resting heart rate and sleep fields are kept but ignored, #2084)
- **THEN** an explicit save rejects any other value and a non-strict read clears it; changing the sex, the body source or the timezone requests a recomputation of the stored local load, and an unset sex makes the heart-rate load use the male TRIMP constants and mark the value as assumed.

#### Scenario: Missing or malformed stored profile
- **WHEN** no valid profile JSON is stored
- **THEN** profile reads return the implemented defaults, including the pyramidal training model; a non-strict legacy invalid timezone falls back to Europe/Berlin rather than requiring an empty database.

#### Scenario: Retired weekly plan
- **WHEN** a stored profile, or a database restored from an older backup, still carries the retired `weekly_plan` field
- **THEN** profile reads and saves ignore it, and the next profile save stores the profile without it (#4639).

#### Scenario: Default values
- **WHEN** no profile is stored
- **THEN** every field is empty except `sports` "Cycling", `training_model` "pyramidal", `coaching_style` "Supportive, direct, and evidence-aware" and `timezone` (the `TZ` environment variable read at start, else "Europe/Berlin"); a null value is stored as empty text. The field list is in docs/api-routes.md under `PUT /api/profile`.

#### Scenario: Number fields
- **WHEN** an explicit save changes `weight_kg`, `height_cm`, `body_fat_pct` or `sleep_target_hours`
- **THEN** the value (decimal comma allowed) must be finite and within 20 to 300 kg, 50 to 250 cm, 1 to 70 % or 4 to 12 hours, else the save fails with 400 and the German bound message; it is stored as the shortest decimal text, and a stored value that the save does not change is kept unvalidated.

#### Scenario: Local clock
- **WHEN** the athlete's "today" or "now" is needed
- **THEN** it is computed at that moment in the saved timezone (Europe/Berlin when the stored one is invalid, the system's local time when the timezone database cannot supply the zone), so the local date changes only at local midnight and a local time inside a daylight-saving gap is never produced.

#### Scenario: Calendar date parsing
- **WHEN** a stored or provider value is read as a calendar date
- **THEN** `YYYY-MM-DD` and ISO timestamps are accepted (the timestamp's own date is taken, no conversion) and other text is rejected; a tolerant read of legacy text falls back to its first ten characters.

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/athlete/clock.py:AthleteLocalClock`
- `backend/athlete/local_date.py:LocalDate.parse`
- `backend/athlete/local_date.py:iso_date_prefix`
- `backend/athlete/profile.py:_normalize_numbers`
- `backend/athlete/profile.py:_normalize_preferred_sources`
- `backend/athlete/profile.py:_normalize_sex`
- `backend/athlete/profile.py:DEFAULT_PROFILE`
- `backend/athlete/profile.py:normalize_profile`
- `backend/athlete/profile.py:ProfileService.get_from_db`
- `backend/athlete/profile.py:timezone_name`
- `backend/performance/local_tss.py:trimp_sex`
- `tests/test_athlete_clock.py:test_invalid_profile_timezone_uses_existing_default`
- `tests/test_athlete_clock.py:test_local_date_advances_across_dst_midnight`
- `tests/test_athlete_clock.py:test_local_date_is_stable_across_utc_midnight`
- `tests/test_athlete_clock.py:test_local_time_skips_dst_gap`
- `tests/test_athlete_clock.py:test_timezone_lookup_failure_falls_back_to_system_local_time`
- `tests/test_athlete_profile.py:test_defaults_preserve_profile_contract_and_import_time_timezone_fallback`
- `tests/test_athlete_profile.py:test_known_values_are_stringified_trimmed_and_limited`
- `tests/test_athlete_profile.py:test_preferred_sources_accept_known_providers_only`
- `tests/test_athlete_profile.py:test_reads_keep_legacy_number_text_and_strict_keeps_unchanged_values`
- `tests/test_athlete_profile.py:test_sex_is_male_female_or_unset_and_rejects_unknown_only_when_strict`
- `tests/test_athlete_profile.py:test_strict_number_fields_reject_text_and_out_of_range_values`
- `tests/test_athlete_profile.py:test_timezone_name_raises_exact_strict_error`
- `tests/test_athlete_profile.py:test_training_model_defaults_and_rejects_unknown_only_when_strict`
- `tests/test_athlete_profile.py:test_unknown_fields_are_ignored`
- `tests/test_athlete_profile_service.py:test_get_returns_default_for_missing_or_malformed_payload`
- `tests/test_characterization_recovery.py:test_sleep_target_bounds_and_falsy_zero_target`
- `tests/test_local_date.py:test_iso_date_prefix_parses_dates_timestamps_and_legacy_values`
- `tests/test_local_tss.py:test_unknown_sex_takes_the_assumed_male_constants`

### Requirement: AP2 Partial profile edits and optimistic Coach conflicts
The system SHALL preserve unsubmitted profile fields on the profile patch API and require exact expected field values for a Coach batch, with atomic rejection of stale or invalid batches.

#### Scenario: Profile patch
- **WHEN** `/api/profile` receives a valid partial update such as height only
- **THEN** it merges against the profile read in the transaction and preserves saved names, preferences and other omitted fields.

#### Scenario: Weight and body fat are no profile fields
- **WHEN** a profile save or a Coach `update_profile` names `weight_kg` or `body_fat_pct`
- **THEN** the save keeps the stored values and adds no history entry for them, and the Coach batch is rejected as invalid; Körper enters both (athlete decision, #3640).

#### Scenario: Coach partial update
- **WHEN** `update_profile` supplies distinct known fields with their current expected values and local-profile authority
- **THEN** only those fields change and the receipt identifies the fields stored locally.

#### Scenario: Later-field conflict
- **WHEN** any expected value differs, a field is unknown/duplicated, or operation/scope authorization is missing
- **THEN** the whole Coach batch is rejected without applying earlier fields.

#### Scenario: Coach thresholds (#4525)
- **WHEN** `update_profile` carries `thresholds` (the shape of `PUT /api/profile`), with or without `changes`
- **THEN** they go through the threshold change use case in the same transaction as the fields: a `lt1_hr` is the athlete's own value (`measured`), a null one clears the LT1, `first_threshold_hr` and `first_threshold_origin` stay read-only as fields, and the result adds `threshold_receipt` (`text`, `hints`, `previews`) without its undo batch, which is the turn's; a call that changes nothing is `unchanged`.

Evidence: `backend/athlete/profile.py:ProfileService.patch`; `backend/http_api/athlete_put.py:AthletePutRoutes.routes`; `backend/coach/profile_update.py:CoachProfileUpdateService.apply`; `tests/test_mcp_writes.py:McpWriteTests.test_thresholds_are_one_profile_write_with_their_receipt_and_undo`, `tests/test_mcp_writes.py:McpWriteTests.test_an_lt1_over_mcp_is_the_athletes_own_and_its_origin_stays_read_only`; `tests/test_athlete_profile_service.py:test_patch_with_only_height_keeps_name_and_normalizes_changed_field`, `tests/test_athlete_profile_service.py:test_patch_keeps_the_stored_weight_and_body_fat_as_data`; `tests/test_coach_profile_update.py:test_weight_and_body_fat_are_not_profile_fields_for_the_coach`, `tests/test_coach_profile_update.py:test_valid_batch_saves_only_selected_fields`, `tests/test_coach_profile_update.py:test_later_field_conflict_aborts_entire_batch`, `tests/test_coach_profile_update.py:test_authorization_precedes_profile_read_and_write`.

### Requirement: AP3 Location invalidation on profile save and undo
The system SHALL invalidate location-derived weather state only when the saved weather location changes, within the transaction of the profile save or of the undo that restores a profile. A profile save never writes competitions; they change only through the competition service.

#### Scenario: Location unchanged or restored
- **WHEN** location stays the same
- **THEN** its weather cache is retained; changing or restoring a different location invokes the location-change invalidation hook, and the profile audit record of a save is written in the same transaction.

Evidence: `backend/athlete/profile.py:ProfileService.save_in_transaction`, `backend/athlete/profile.py:ProfileService.restore_in_transaction`, `backend/http_api/athlete_put.py:AthletePutRoutes.routes`; `tests/test_http_athlete_put_routes.py:test_athlete_context_route_is_gone`; `tests/test_athlete_profile_service.py:test_same_location_keeps_weather_cache_and_skips_unchanged_history`, `tests/test_athlete_profile_service.py:test_restore_of_location_change_invokes_location_hook_and_clears_weather`.

### Requirement: AP4 Validated daily subjective check-ins
The system SHALL store a check-in for an explicit nonfuture calendar date or athlete-local today, validate score/minute bounds and bounded text, and expose today's and recent athlete-entered feedback separately from providers.

#### Scenario: Valid local check-in
- **WHEN** the athlete supplies daily form, illness, pain, availability, notes or scores
- **THEN** the date defaults to local today, scores are whole numbers from 0 through 10 or unknown, available minutes whole numbers from 0 through 1440 or unknown (a fraction or a boolean is rejected, never cut), and bounded text is saved by date.

#### Scenario: Invalid date or values
- **WHEN** a future/invalid date, invalid score or invalid available-minute value is supplied
- **THEN** validation rejects the check-in instead of saving a partial row.

#### Scenario: Read today's feedback
- **WHEN** feedback context is requested
- **THEN** it includes today's matching row or null and at most fourteen recent rows from the bounded local list, with an athlete-entered scope label.

#### Scenario: Check-in score direction
- **WHEN** check-in scores reach the Coach
- **THEN** soreness and stress read 0–10 with higher worse, motivation 0–10 with higher better and session RPE 0–10 with higher harder, labelled as the local check-in scale and never mixed with a provider rating on another scale.

#### Scenario: Text limits and storage
- **WHEN** a check-in is saved
- **THEN** `day_form` and `availability_notes` are cut to 2000 characters, `illness` and `pain` to 1000 and `notes` to 4000; there is at most one check-in per calendar day in `athlete_checkins` (primary key `checkin_date`), and the tag answers and the day status live beside the row under the keys `checkin_tags:<date>` and `checkin_day_status:<date>`.

#### Scenario: Who writes and what is read
- **WHEN** a check-in changes
- **THEN** it was written by the Coach save (which merges, see AP5), by the athlete's check-in form (a button on the calendar's today, any earlier day by its date in the form; `POST /api/checkins`, the same save, sending only the changed fields; `GET /api/checkins?date=` reads the day it starts from), by the approval of an illness pause (TP11 of training-plans-and-adaptation) or by an undo; `GET /api/feedback` returns `checkins` (the 30 newest), `local_feedback` and `activity_feedback`, and a check-in list is never longer than 365 days.

Evidence: `backend/athlete/checkins.py:CHECKIN_TEXT_LIMITS`, `backend/athlete/checkins.py:CheckinService.list`, `backend/athlete/checkins.py:normalize_checkin`, `backend/athlete/checkins.py:CheckinService.save`, `backend/athlete/checkins.py:CheckinService.context`, `backend/http_api/feedback_post.py:FeedbackPostRoutes._checkin`, `public/checkin-form.js`; `tests/test_http_feedback_post.py:test_check_in_post_saves_through_the_coach_use_case`; `tests/test_athlete_checkins.py:test_day_reads_one_stored_day_with_its_answers_and_refuses_a_bad_date`; `tests/test_athlete_checkins.py:test_normalize_checkin_defaults_date_and_normalizes_values`, `tests/test_athlete_checkins.py:test_normalize_checkin_rejects_invalid_and_future_dates`, `tests/test_athlete_checkins.py:test_bounded_score_rejects_non_integer_and_out_of_range_values`, `tests/test_athlete_checkins.py:test_context_limits_recent_and_uses_today`, `tests/test_athlete_checkins.py:test_list_clamps_limit`, `tests/test_athlete_checkins.py:test_normalize_checkin_trims_and_limits_all_text_fields`; `backend/canonical/rating_scales.py:LOCAL_CHECKIN_SCALES`, `backend/coach/prompt.py` (rating-scale rule).

### Requirement: AP5 Coach check-in merging and explicit clearing
The system SHALL preserve existing daily scores/text/minutes when Coach updates omit or leave them empty, and SHALL clear only fields explicitly listed in a validated nonconflicting clear-fields list.

#### Scenario: Partial correction
- **WHEN** `save_checkin` changes one field while others are omitted, empty or use the supported unknown sentinel
- **THEN** existing preserved fields remain stored for that date and the result identifies local storage.

#### Scenario: Explicit clear
- **WHEN** the athlete asks to remove listed supported fields and the Coach supplies valid unique clear-fields names
- **THEN** only those listed values are cleared while other saved fields remain.

#### Scenario: Contradictory clear
- **WHEN** a clear field also supplies a nonempty value, or names are unknown, duplicated or malformed
- **THEN** the update is rejected without silently erasing unrelated feedback.

Evidence: `backend/athlete/checkins.py:coach_clear_fields`, `backend/athlete/checkins.py:CheckinService.save_coach`; `backend/coach/athlete_record_tools.py:CoachAthleteRecordToolService.execute`; `tests/test_athlete_checkins.py:test_save_coach_merges_omitted_and_minus_one_values`, `tests/test_athlete_checkins.py:test_save_coach_clear_fields_removes_listed_values_and_keeps_omitted`, `tests/test_athlete_checkins.py:test_save_coach_rejects_clear_field_that_also_has_value`, `tests/test_athlete_checkins.py:test_save_coach_rejects_invalid_clear_fields`.

### Requirement: AP6 Explicit day status, tags and durable check-in saves
The system SHALL preserve unknown versus confirmed day status and yes/no tags, commit check-in state before returning its follow-up read, and preserve a committed save if that later read fails.

#### Scenario: Confirmed rest or pause and tags
- **WHEN** a check-in supplies day_status as unknown/rest/pause and known travel, late-meal or high-stress boolean answers
- **THEN** the system persists those values; omission preserves separately saved status/tags, and a supplied tag object replaces that day's tag answers.

#### Scenario: Unconfirmed tag value
- **WHEN** a supplied tag is unknown or has a nonboolean answer
- **THEN** it is rejected rather than interpreted as false or inferred from illness or missing activity data.

#### Scenario: Illness symptoms
- **WHEN** an illness report ("Ich bin krank" on the infection hint, `POST /api/infection-hint/ill`) or a Coach check-in save supplies `symptoms`, a list of the ids schnupfen, halsschmerzen, husten, kopfschmerzen, fieber, gliederschmerzen, muedigkeit, brust_atemnot, magen_darm
- **THEN** they are stored beside the day's row (key-value, no schema change), omission keeps them, an empty list removes them, undo restores them, an unknown id is rejected, and a Coach save writes them only from the athlete's own message; any selected symptom means rest only for planning and the Coach.

#### Scenario: Structured complaints
- **WHEN** a check-in supplies `complaints`, each with a body area from the fixed list (foot, ankle, achilles, calf, shin, knee, thigh_front, thigh_back, hip, groin, lower_back, upper_back_neck, shoulder, arm_elbow, hand_wrist, other), a side (left, right, both, none) and a severity of 0 to 10, at most 8 and each area and side once
- **THEN** they are stored beside the day's row with the free pain text unchanged, omission keeps them, an empty list removes them, a Coach save shows a receipt whose undo restores the day's complaints, and an unknown area or side, a missing or out-of-range severity or a repeated area and side is rejected without a write (#3766)

#### Scenario: Storage failure versus read failure
- **WHEN** the upsert fails
- **THEN** the transaction rolls back; if the save commits but its follow-up list fails, the committed check-in remains available for a later read.

Evidence: `backend/athlete/checkins.py:normalize_checkin`, `backend/athlete/checkins.py:CheckinService._save_normalized`, `backend/athlete/checkins.py:CheckinService.list`; `tests/test_training_record_features.py:test_checkin_rejects_non_boolean_and_unknown_tag_answers`; `tests/test_athlete_checkins.py:test_save_upserts_and_returns_saved_row`, `tests/test_athlete_checkins.py:test_save_rolls_back_failed_upsert`, `tests/test_athlete_checkins.py:test_save_preserves_committed_upsert_when_followup_read_fails`. The requirement describes persisted tri-state data; universal semantic enforcement of athlete confirmation is not claimed.

### Requirement: AP7 Exact completed-activity feedback
The system SHALL save subjective notes, optional finite session RPE from 0 through 10 and bounded deviation reasons against a resolved existing activity, preserving omitted fields and keeping feedback separate from daily/provider records. An activity exists when its local session id, or the provider activity id of an active record of any provider, leads to a live canonical session.

#### Scenario: Existing activity and partial edit
- **WHEN** the Coach or the detail view saves nonempty feedback for a live canonical session by local or provider ID, including a Garmin- or Wahoo-only session
- **THEN** it resolves the activity reference, stores local feedback, preserves omitted fields and attaches that feedback to activity reads.

#### Scenario: Empty, unknown or invalid feedback
- **WHEN** the Coach submits empty observations, an id that leads to no live canonical session, or invalid/nonfinite/out-of-range RPE
- **THEN** the save fails rather than creating a completed activity or inventing feedback.

#### Scenario: Explicit removal
- **WHEN** the authorized delete-feedback tool clears notes, RPE and deviation reason for an activity that carries no session purpose marking (see "Athlete marking of the session purpose" in activity-analysis-and-feedback)
- **THEN** the local feedback row is removed without deleting the activity or altering provider feedback; a row that still holds a purpose marking is kept.

Evidence: `backend/activities/feedback.py:normalize_activity_feedback`, `backend/activities/feedback.py:ActivityFeedbackService.save_coach`, `backend/db/canonical_store.py:live_session_id`, `backend/activities/feedback.py:ActivityFeedbackService._save`, `backend/activities/feedback.py:_is_cleared`, `backend/activities/feedback.py:ActivityFeedbackService.attach_to_activities`; `backend/coach/athlete_record_tools.py:CoachAthleteRecordToolService.execute`; `tests/test_activity_feedback.py:test_rpe_only_preserves_notes_and_explicit_clear_deletes`, `tests/test_activity_feedback.py:test_coach_save_requires_a_live_canonical_session`, `tests/test_activity_feedback.py:test_attach_finds_feedback_older_than_the_newest_500_rows`; `tests/test_coach_tool_coverage.py:test_daily_feedback_and_activity_feedback_are_separate_from_profile`.

### Requirement: AP8 Versioned local equipment records
The system SHALL save explicitly entered main equipment/components with validated sport, parent, start date, initial usage and personal service/lifetime intervals, preserving historical references on archival and rejecting stale revisions.

#### Scenario: Create or update equipment
- **WHEN** a valid equipment record is created or edited with its current exact revision
- **THEN** local data is persisted with an incremented revision and source label; linked Garmin identity metadata is preserved by the implemented update policy.

#### Scenario: Missing sport/parent or stale edit
- **WHEN** an item is marked sport-pending or parent-pending, or an edit uses an obsolete revision
- **THEN** unresolved details remain visible for athlete clarification, invalid assignment is blocked and a stale edit returns a conflict rather than overwriting newer state.

#### Scenario: One-time Garmin initialization
- **WHEN** a current nonempty Garmin inventory is first available
- **THEN** supported gear is imported once; later syncs refresh Garmin-owned mileage rather than overwriting athlete-owned fields, while an empty initial inventory leaves import recoverable.

#### Scenario: Field bounds
- **WHEN** an item is saved
- **THEN** only the known fields are accepted (an unknown key is 400 "Ungültige Ausrüstung."): the name has 1 to 200 characters, `kind` is `shoes`, `bike`, `component` or `other`, `status` is `active` (default) or `archived`, `start_date` lies between 2010-01-01 and today, `id` is a UUID, `initial_distance_km` (0 to 1,000,000) and `initial_hours` (0 to 100,000) are required numbers, and the optional `maintenance_km`, `maintenance_hours` and `lifetime_target_km` use the same ranges, the lifetime target being above 0.

#### Scenario: Components
- **WHEN** a component is saved
- **THEN** it needs an existing parent that is no component, has no parent itself, is not the item and has the same sport and environment; only a component may have a parent.

#### Scenario: Athlete saves without the Coach
- **WHEN** the athlete creates, edits or retires an item through `POST /api/equipment` (session and CSRF, body at most 16 KiB)
- **THEN** the same validation and change history with receipt and undo apply as for the Coach, Garmin is never required, and every save with `status` `archived` (retiring, or editing a retired item) is refused with 409 "Das Ausmustern muss bestätigt werden." unless the request carries `"confirmed": true`; a new item beyond the 100th is refused with 409 "Höchstens 100 Ausrüstungsgegenstände.", and a non-text `kind` or `status` is a 400.

#### Scenario: Unknown or stale item
- **WHEN** the id is unknown or `expected_revision` differs from the stored revision
- **THEN** the answer is 404 "Ausrüstung nicht gefunden." or 409 "Ausrüstung geändert; neu lesen.".

#### Scenario: Open sport
- **WHEN** a main item that is still as imported from Garmin has an open sport and neither a parent nor components
- **THEN** it takes the sport that at least 3 of its linked activities and at least 75 % of all of them share (unknown and other types count in the total); an item the athlete saved keeps its sport.

Detailed contract: the records are JSON values under the keys `equipment:<uuid>`, `equipment_assignment:<session id>`, `equipment_planned:<planned unit id>`, `equipment_rule:<kind>`, `equipment_rule_apply:<operation id>` and `equipment_maintenance:<uuid>`, and `garmin_equipment_initialized` marks the one-time import; a read returns `items` (at most 100), `garmin_items`, `sensors`, `garmin_synced_at`, `garmin_freshness`, `assignments` (at most 2000, maintenance events at most 1000) and `scope`.

Evidence: `backend/athlete/equipment.py:_equipment_amounts`, `backend/athlete/equipment.py:_equipment_identity`, `backend/athlete/equipment.py:_equipment_parent`, `backend/athlete/equipment.py:EquipmentService.read`, `backend/athlete/equipment.py:EquipmentService.save`, `backend/athlete/equipment.py:EquipmentService.sync_garmin_snapshot`; `backend/coach/tool_schemas.py:build_structured_tool_schemas` (equipment fields); `tests/test_training_record_features.py:test_empty_initial_gear_snapshot_does_not_finalize_import`, `tests/test_training_record_features.py:test_equipment_requires_initial_values_and_prevents_component_cycles`, `tests/test_training_record_features.py:test_open_sport_is_derived_at_three_quarters_with_three_activities`, `tests/test_training_record_features.py:test_legacy_empty_import_recovers_once_and_preserves_local_equipment`; `tests/test_coach_write_gate.py:test_archiving_equipment_is_a_delete`; `tests/test_coach_tool_coverage.py:test_training_records_and_equipment_tools_use_confirmed_local_state`.

### Requirement: Estimated first threshold from chest-strap RR intervals
The system SHALL show an estimated first threshold heart rate, derived from stored chest-strap RR results, as an estimate and SHALL store it only when the athlete explicitly adopts it, in Zonen & Schwellen or through the Coach on the athlete's own request (Coach zone changes).

#### Scenario: Athlete-level estimate
- **WHEN** at least three good-quality run sessions of the last 60 days hold a DFA-a1 result
- **THEN** the profile shows the median of their values, each as percent of the run threshold HR in effect on its day, with quality, session count and date range, and the Coach sees it in its performance context labelled a research-grade estimate.

#### Scenario: Adopt the estimate
- **WHEN** the athlete adopts the shown estimate
- **THEN** its bpm is stored with the origin `estimated`, its method and window, as the run LT1 valid from today in the dated LT1 store (#4522) through the threshold change use case (#4518), and the answer carries that change's `threshold_receipt` (one undo batch, the cap line and hints as the Schwellen editor's), and the profile shows it; an estimate that changed since it was shown, or a missing one, is refused, and a measured value is replaced only when the request says so.

#### Scenario: Quality and shown values
- **WHEN** the estimate is served
- **THEN** it is the median rounded to 0.1 percent and `good` only from at least 5 qualifying sessions whose values span at most 5 percentage points, else `low`, and carries `percent_lthr`, `bpm` (with today's run threshold heart rate, rounded half up, or null), `sessions`, `quality`, `from`, `to`, `spread_pct` and the source text "Schätzung aus Brustgurt-RR-Intervallen (DFA-α1, Forschungsstand), kein Laborwert".

#### Scenario: Estimate already adopted
- **WHEN** the athlete adopts an estimate whose percent is already stored with the origin `estimated`
- **THEN** nothing is written, no change is recorded and the answer is `{profile, first_threshold_estimate, adopted: false}`, while a stored adoption answers `adopted: true` with its `threshold_receipt` (refusals and their texts in `docs/api-routes.md`).

Evidence: `backend/performance/first_threshold_estimate.py:first_threshold_estimate`, `backend/performance/first_threshold_service.py:FirstThresholdService`; `tests/test_first_threshold_estimate.py`. Added evidence: `tests/first-threshold-estimate.test.cjs`, `tests/test_first_threshold_estimate.py:test_a_stale_or_missing_shown_value_is_refused`, `tests/test_first_threshold_estimate.py:test_adopting_the_value_already_stored_writes_nothing`, `backend/athlete/threshold_change.py:ThresholdChange.change`, `tests/test_first_threshold_estimate.py:test_adopting_stores_bpm_and_origin_with_a_change_receipt`.

### Requirement: Recorded sensors
The system SHALL list the distinct heart rate, power meter and trainer sensors named by recordings, each with its hashed short id, role, manufacturer, product, first and last day and session count; a sensor is not linked to equipment. A serial number SHALL never be stored or shown.

#### Scenario: Registry entries and order
- **WHEN** the athlete's sensors are listed
- **THEN** each distinct role and sensor key is one entry with `id` (the first 16 characters of the key), `role`, `connection`, `manufacturer`, `product`, `first_seen`, `last_seen`, the number of sessions and the sports, newest `last_seen` first; a bundled activity counts once and deleted sessions leave the registry.

Evidence: `backend/athlete/equipment.py:EquipmentService.read`, `backend/canonical/sensor_registry.py:registry`; `tests/test_sensor_equipment.py`.

Added evidence:
- `backend/db/activity_detail_store.py:sensor_uses`
- `tests/test_sensor_sources.py:test_a_merged_session_counts_once_for_a_shared_sensor`
- `tests/test_sensor_sources.py:test_deleted_sessions_leave_the_registry`
- `tests/test_sensor_sources.py:test_registry_deduplicates_a_sensor_across_sessions`

### Requirement: AP9 Explicit equipment assignments and honest usage
The system SHALL assign only resolved canonical completed activities to compatible active main equipment, allow explicit unassignment, and calculate usage from known assignments and supported Garmin links with coverage metadata. Usage, hours, distance, maintenance and sport derivation SHALL read canonical session summaries, so each session counts once whichever providers recorded it.

#### Scenario: Assign or reassign
- **WHEN** the athlete explicitly assigns an existing activity to compatible active main equipment
- **THEN** the local assignment is saved and both old and new equipment usage reflect the current assignment; unknown/component/archived/incompatible equipment is rejected.

#### Scenario: Explicit assignment beats provider link
- **WHEN** Garmin links an activity to gear but a local assignment or unassignment exists
- **THEN** the explicit local decision takes precedence; no favorite bicycle or shoe is ever assigned by inference.

#### Scenario: Planned choice and rule before the provider link
- **WHEN** a session has no own record
- **THEN** the choice of the planned unit its frozen target snapshot names applies (`source` `planned`), else the rule of its kind in effect on its day (`source` `rule`; only sessions on or after the first rule's day are classified), else Garmin's link; usage, hours and distance follow this effective assignment, so a planned choice or rule moves a session's count away from the Garmin-linked item; a session's `equipment_choice` names it as `effective` with `equipment_id` and `source`, while `assigned` and `explicit` describe only the athlete's own record.

#### Scenario: Athlete assigns without the Coach
- **WHEN** the athlete posts `{"activity_id", "equipment_id"}` to `POST /api/equipment/assignment` (session and CSRF, body at most 16 KiB), `null` meaning no equipment
- **THEN** the assignment or unassignment is saved and tracked with receipt and undo exactly as the Coach's.

#### Scenario: Choice for a planned unit
- **WHEN** the athlete posts `{"planned_unit_id", "equipment_id"}` to `POST /api/equipment/assignment` for a live local planned unit, `null` meaning no equipment
- **THEN** the choice is stored under `equipment_planned:<planned unit id>` with receipt and undo (change-history entity `equipment_planned`); the item must be active main equipment of the unit's sport; an unknown or deleted unit answers 404 "Geplante Einheit nicht gefunden."; the planned unit, its payload and its sync state stay unchanged, so nothing reaches a provider.

#### Scenario: Default equipment per kind of session
- **WHEN** the athlete posts `{"kind", "equipment_id", "expected_revision"}` to `POST /api/equipment/rules` (session and CSRF, body at most 16 KiB) for one of `run:intervals`, `run:long`, `run:easy`, `run:race`, `ride:indoor` and `ride:outdoor`, `null` meaning no default
- **THEN** the choice takes effect from today and is appended to the kind's dated history under `equipment_rule:<kind>` (a second choice on the same day replaces that day's), tracked with receipt and undo as entity `equipment_rule`; a stale revision answers 409 "Regel geändert; neu lesen." and an item that is not active main equipment of the kind's sport 400; a run's kind follows its focus (tempo, threshold, VO₂max, anaerobic and test are intervals, long is long, a race focus or purpose is race, anything else easy), a ride's whether it took place indoors (virtual counts as indoors).

#### Scenario: Coach planned choice and default rules
- **WHEN** the athlete asks the Coach to choose a planned unit's equipment or to set, count or apply a kind's default (#3957)
- **THEN** `assign_activity_equipment` with `planned_unit_id` uses the same service call as the route under scope `local_equipment`.

#### Scenario: Rule applied to earlier sessions
- **WHEN** the athlete previews a rule with `GET /api/equipment/rules/preview?kind=` and confirms with `{"kind", "confirmed": true}` at `POST /api/equipment/rules/apply`
- **THEN** every earlier session of that kind (before the day the rule's current choice took effect) without an own choice that could take the item by hand (an indoor session never takes an outdoor item) gets the rule's item as a record with `source` `rule` and one operation id; the item is checked again in every chunk; one that is no longer active stops the apply with 409 before its first chunk, and after it the chunks written so far stay and the answer carries their count, the undo reference and `stopped` `equipment_not_active`, written in chunks of at most 200 sessions per transaction; one change-history row (`equipment_rule_apply`) stands for the whole apply, so a large apply never evicts the 1000-row history, and its undo removes every record that still carries the operation id while a session the athlete changed since keeps that choice; a second undo, an apply without `confirmed: true`, without a rule or while an apply of the same kind runs answers 409.

#### Scenario: Choice and suggestion for one session
- **WHEN** one session's details are read
- **THEN** `equipment_choice` lists the items it can take (`options` with id and name), its own explicit choice (`assigned`, `explicit`) and `suggested`: the item last explicitly assigned to a session of the same sport pair (indoor and outdoor apart) that this session can still take, else null; the suggestion is derived on each read, never stored and never assigned without the athlete.

#### Scenario: Bounded lists and incomplete history
- **WHEN** assignment display exceeds its list bound or provider history is incomplete/stale
- **THEN** usage still counts eligible known assignments, the list avoids splitting one activity's gear and incomplete coverage remains explicit.

#### Scenario: Sessions from any provider
- **WHEN** a Garmin- or Wahoo-only session is assigned or linked by a Garmin gear item, and a session bundled from several providers is assigned
- **THEN** each counts once in usage, hours, distance and maintenance; a new assignment is stored under the session it was made for, and an earlier assignment stored under a provider record id or an alias session id still applies (the session-id assignment wins over it, else the newest).

#### Scenario: Usage totals
- **WHEN** usage is read
- **THEN** it counts the sessions whose effective assignment names the item (for a component its parent) from the item's start date to today, and a main item linked to Garmin gear counts every session Garmin lists; `distance_km` is Garmin's total for a Garmin-linked item (unknown when Garmin gave none), else the initial distance plus the session distances, and `hours` is the initial hours plus the session durations.

#### Scenario: Lifetime target
- **WHEN** no local lifetime target is saved
- **THEN** Garmin's maximum is the target and follows Garmin; a saved positive local target is kept.

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/athlete/equipment.py:_assignment_list`
- `backend/athlete/equipment.py:EquipmentService._assign_planned`
- `backend/athlete/equipment.py:EquipmentService.save_rule`
- `backend/athlete/equipment.py:session_kind`
- `backend/athlete/equipment.py:EquipmentService.apply_rule`
- `backend/athlete/equipment.py:EquipmentService._implied_assignments`
- `tests/test_training_record_features.py:test_manual_beats_planned_beats_rule_beats_the_garmin_link`
- `tests/test_training_record_features.py:test_rules_and_planned_carry_over_keep_a_heavy_equipment_read_fast`
- `tests/test_equipment_history.py:test_a_confirmed_apply_spans_chunks_and_one_undo_takes_back_what_is_still_its`
- `tests/test_equipment_history.py:test_an_apply_needs_confirmation_a_rule_and_no_running_apply_of_its_kind`
- `tests/test_equipment_history.py:test_a_rule_takes_effect_today_keeps_its_history_and_undoes`
- `tests/test_equipment_history.py:test_session_kinds_follow_the_focus_for_runs_and_the_place_for_rides`
- `tests/test_equipment_history.py:test_a_planned_choice_is_tracked_undoable_and_leaves_the_unit_alone`
- `tests/test_equipment_history.py:test_a_planned_choice_needs_a_live_unit_and_a_matching_active_item`
- `backend/athlete/equipment.py:_counts_for`
- `backend/athlete/equipment.py:_effective_assignments`
- `backend/athlete/equipment.py:_session_assignments`
- `backend/athlete/equipment.py:_update_garmin_lifetime_target`
- `backend/athlete/equipment.py:_update_usage`
- `backend/athlete/equipment.py:EquipmentService.assign`
- `backend/athlete/equipment.py:_assignment_choice`
- `backend/http_api/equipment_post.py:EquipmentPostRoutes`
- `tests/test_equipment_history.py:test_a_session_read_offers_its_items_and_suggests_the_last_assigned`
- `tests/test_equipment_post_route.py:test_retiring_needs_an_explicit_confirmation_in_the_request`
- `backend/athlete/equipment.py:EquipmentService.read`
- `tests/test_equipment_canonical_sessions.py:test_an_assignment_under_an_alias_session_id_applies_and_newest_wins`
- `tests/test_equipment_canonical_sessions.py:test_an_assignment_under_the_session_id_wins_over_a_legacy_one`
- `tests/test_equipment_canonical_sessions.py:test_assignment_stored_under_a_provider_id_still_applies`
- `tests/test_equipment_canonical_sessions.py:test_bundled_session_counts_once_under_its_session_id`
- `tests/test_equipment_canonical_sessions.py:test_garmin_gear_links_the_garmin_only_session_and_the_bundled_one`
- `tests/test_equipment_canonical_sessions.py:test_wahoo_only_session_counts_in_usage_hours_distance_and_maintenance`
- `tests/test_training_record_features.py:test_assignment_list_is_bounded_but_usage_counts_every_link`
- `tests/test_training_record_features.py:test_assignment_list_limit_keeps_activities_whole`
- `tests/test_training_record_features.py:test_equipment_assignment_is_explicit_and_unassignable`
- `tests/test_training_record_features.py:test_explicit_assignment_and_unassignment_beat_the_garmin_link`

### Requirement: AP10 Maintenance events without invented material diagnosis
The system SHALL record explicitly completed equipment maintenance within the item's valid date range, preserve lifetime usage/history, and report personal interval progress with unknown or partial measurements honestly.

#### Scenario: Valid maintenance
- **WHEN** the athlete records maintenance for an existing item from its start date through local today
- **THEN** the event is persisted with bounded notes and the applicable known usage snapshot, without resetting lifetime usage or deleting earlier events.

#### Scenario: Invalid maintenance date
- **WHEN** the item is missing, the date precedes its start, or the date is in the future
- **THEN** no maintenance event is saved.

#### Scenario: Same-day or incomplete ordering
- **WHEN** a service interval depends on session history with same-day ordering unknown or a stale/truncated Garmin activity list
- **THEN** maintenance counters use the implemented later-calendar-day rule and mark incomplete coverage rather than diagnosing wear or replacement need.

#### Scenario: Maintenance interval
- **WHEN** a maintenance event exists
- **THEN** only sessions on a later calendar day count after it; `maintenance_due` is true when distance or hours reached the interval, null when they did not but a same-day session, a missing measure, an unknown Garmin distance or a partial Garmin list leaves it uncertain, else false; `maintenance_coverage` is `partial` or `known_assignments`.

Evidence: `backend/athlete/equipment.py:_maintenance_uncertain`, `backend/athlete/equipment.py:EquipmentService.maintain`, `backend/athlete/equipment.py:_maintenance_usage`, `backend/athlete/equipment.py:_lifetime_projection`; `tests/test_training_record_features.py:test_garmin_linked_sessions_feed_maintenance_usage`, `tests/test_training_record_features.py:test_truncated_or_stale_garmin_list_makes_session_maintenance_partial`; `tests/test_equipment_post_route.py:test_maintenance_post_delegates_to_equipment_service`; `tests/test_coach_tool_coverage.py:test_training_records_and_equipment_tools_use_confirmed_local_state`.

### Requirement: Authoritative local zone edits and undo
The athlete SHALL be able to read and explicitly edit local zones and thresholds for riding, running and swimming (power, heart rate or pace) through Profil → Zonen & Schwellen, one page per sport. Saves SHALL validate units, three to seven ascending boundaries and the required threshold, preserve provider alternatives and record change history with undo. Confirmed local configuration SHALL remain authoritative across provider refresh and restart.

#### Scenario: Valid local edit
- **WHEN** an authenticated athlete saves valid local zone boundaries for a sport and metric
- **THEN** effective calendar/plan configuration uses those boundaries, the provider alternative remains separately visible and the save produces an undoable receipt.

#### Scenario: Invalid boundaries
- **WHEN** a save contains nonfinite, incompatible-unit or nonascending boundaries
- **THEN** the whole edit fails without partially modifying existing zones or history.

#### Scenario: Removal needs confirmation
- **WHEN** the athlete removes local zones
- **THEN** the request is rejected unless it carries an explicit confirmation, the provider zones apply again afterwards, and the removal produces an undoable receipt.

#### Scenario: Stale threshold warning
- **WHEN** an active FTP, lactate-threshold heart rate or threshold pace is older than 56 days, is past its source's age limit, comes from Garmin while the unofficial Garmin SDK is failing, or a locally saved indoor FTP is older than 56 days
- **THEN** the zone view lists one line per threshold with its value, source and age (or the reason it is no longer used), asks to save new values locally, and names the count in the closed section's summary line and the status strip without opening the section; fresh thresholds, an undated local value, and indoor rides without a saved indoor FTP (they use the cycling FTP) produce no warning, and no value is estimated.

#### Scenario: Undo after provider refresh
- **WHEN** a saved local zone edit is undone after a provider refresh
- **THEN** the previous local state is restored and effective selection follows local authority or the applicable provider alternative when no local configuration remains.

#### Scenario: Dating of a local configuration
- **WHEN** a local configuration is saved
- **THEN** it applies from `valid_from` (default today, never a future day) and earlier days keep their old value; `from_beginning: true` stores it undated.

#### Scenario: Undo keeps the age of the value
- **WHEN** a zone change is undone
- **THEN** the restored value keeps the save date it had, so an old threshold does not look freshly confirmed.

#### Scenario: Effective configuration of a day
- **WHEN** the zone configuration of one metric, sport and day is chosen
- **THEN** a local configuration precedes Garmin's, then Wahoo's; within a source the sport's own configuration precedes Garmin's sport-less set, an indoor configuration (indoor and virtual sessions only) precedes an environment-free one and the latest start wins; a day before every provider configuration is stood in for by the earliest one that starts at most 90 days later.

#### Scenario: Thresholds of a day
- **WHEN** the threshold of a day is resolved
- **THEN** a local configuration's threshold leads every kind, a Garmin watch zone set valid on that day leads the threshold heart rate only, and any other provider configuration only fills a threshold that no source-policy value supplies.

#### Scenario: Standard limits and source labels
- **WHEN** no local or provider zone configuration applies to a sport and metric
- **THEN** the fixed standard limits apply and the source reads "Standardzonen": power zones end at 55, 75, 90, 105, 120 and 150 % of the FTP, heart-rate zones at 68, 83, 94 and 105 % of the threshold heart rate and pace zones at 77.5, 87.7, 94.3, 100, 103.4 and 111.5 % of the threshold speed; the other sources read "lokale Zonen", "Garmin-Zonen" and "Wahoo-Zonen".

#### Scenario: Converting limits
- **WHEN** limits are converted to zone numbers
- **THEN** percent limits count only with the threshold as their basis; absolute limits are divided by the threshold the settings carry, Garmin's after adding 0.5 to each; absolute heart-rate limits without a threshold heart rate use 90 % of the maximum heart rate as reference and the source then reads "… (Bezug 90 % der Max-HF)"; a configuration with fewer than two limits is ignored; a value exactly on a limit belongs to the lower zone and everything above the last limit to the top zone.

#### Scenario: Warning payload and dating
- **WHEN** `GET /api/zones` carries `threshold_warnings`
- **THEN** it is `{stale_after_days: 56, sdk_failure, items}`, `sdk_failure` being set only when a checked value is Garmin's, and each item names `metric`, `sport`, `label` ("FTP Rad", "FTP Laufen", "LSHF Rad", "LSHF Laufen", "Schwellenpace" or "Indoor-FTP" with metric `indoor_ftp`), `value`, `value_text` (a pace as "m:ss /km"), `source`, `source_label`, `dated_on`, `age_days` and `reason` (`stale`, `expired` or `sdk_failed`).

#### Scenario: Dating of a threshold
- **WHEN** an active threshold is dated
- **THEN** a local value counts from its `valid_from`, else from its last save, a Garmin watch zone set from its start or, when later, from the day Garmin last reported the same value, and a provider observation from its observed day; a local value without any date is not judged and hides an expired provider value, and a failed read gives no warning and logs `threshold_staleness_failed`.

Detailed contract: the payload, response and error contract of `GET /api/zones`, `PUT /api/zones` and `PUT /api/zones/remove` is in docs/api-routes.md.

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/activities/zone_settings.py:effective_zone_configuration`
- `backend/activities/zone_settings.py`
- `backend/athlete/zones.py:local_configuration`
- `backend/athlete/zones.py:ZoneConfigurationService.remove`
- `backend/athlete/zones.py:ZoneConfigurationService.restore_in_transaction`
- `backend/athlete/zones.py:ZoneConfigurationService.save`
- `backend/http_api/athlete_put.py:AthletePutRoutes._handle_zones`
- `backend/performance/threshold_staleness.py:assess_thresholds`
- `backend/performance/threshold_staleness.py`
- `public/settings.js::removeZones`
- `public/settings.js::saveZones`
- `public/settings.js::zoneWarningLine`
- `tests/test_dated_threshold_parity.py:test_a_sport_specific_value_of_the_same_day_wins`
- `tests/test_dated_threshold_parity.py:test_local_configuration_leads_the_watch_everywhere`
- `tests/test_dated_threshold_parity.py:test_only_garmin_values_are_carried_over`
- `tests/test_threshold_staleness.py:AssessTests.test_indoor_ftp_is_judged_only_when_the_athlete_set_one`
- `tests/test_threshold_staleness.py:AssessTests.test_stale_threshold_names_value_source_and_age`
- `tests/test_threshold_staleness.py:ServiceTests.test_indoor_rides_use_the_ride_ftp_without_a_warning`
- `tests/test_threshold_staleness.py:test_a_failing_read_gives_none`
- `tests/test_threshold_staleness.py:test_local_value_dates_by_valid_from_else_last_save`
- `tests/test_threshold_staleness.py:test_undated_local_value_hides_the_expired_provider_value`
- `tests/test_zone_configuration_canonical.py:LocalZoneEditTests.test_an_invalid_edit_changes_nothing`
- `tests/test_zone_configuration_canonical.py:LocalZoneEditTests.test_removal_needs_confirmation_and_can_be_undone`
- `tests/test_zone_configuration_canonical.py:LocalZoneEditTests.test_save_keeps_provider_alternatives_and_survives_a_refresh`
- `tests/test_zone_configuration_canonical.py:LocalZoneEditTests.test_undo_restores_the_previous_local_state_after_a_refresh`
- `tests/test_zone_configuration_canonical.py:LocalZoneEditTests.test_a_future_start_is_rejected`
- `tests/test_zone_configuration_canonical.py:LocalZoneEditTests.test_undo_restores_the_save_date_of_the_restored_value`
- `tests/test_zone_settings.py:test_zone_models_with_fewer_zones_keep_their_own_limits`
- `tests/test_zone_settings.py`
- `tests/zone-warnings.test.cjs`

Backup/restore of local zones has no dedicated test.

### Requirement: Zones and thresholds on one page per sport
Profil SHALL order its closed sections Person, Ziele & Woche, Zonen & Schwellen, Training; the former section Quellen & Coach is dissolved, so Person holds the Schlafziel and the Coaching-Stil (same fields, same save, #4649). Zonen & Schwellen SHALL show one page per sport with LT1 and LT2 on top and every zone kind of the sport below, each with its source and a "Bearbeiten" that opens the editor prefilled with the values in effect today; saving stores local values only.

#### Scenario: Thresholds
- **WHEN** the athlete opens a sport's page
- **THEN** the rows "Aerob (LT1)" and "Anaerob (LT2)" ("Anaerob (LT2) / FTP" for cycling) show the power or pace and the heart rate, LT2 from the current performance values with the date they apply from, LT1 from the performance thresholds; a small yellow "i" on each row opens its origin (LT2's provider, per value when they differ; LT1's "gemessen", "aus der Herzfrequenzvariabilität", "aus eigenen Einheiten" or "Standardwert" per value), and the box offers "Bearbeiten"; a missing value shows "—".

#### Scenario: Aus Einheiten schätzen (#4518)
- **WHEN** Zonen & Schwellen shows a sport's thresholds
- **THEN** under the grid "Aus Einheiten schätzen" holds one switch "6 Wochen", "8 Wochen" (default) and "12 Wochen" for every method, then the list "Aerob (LT1)" and the list "Anaerob (LT2)" read from `GET /api/thresholds/estimates?weeks=`: run LT1 DFA-α1 0,75, the last good step test and the pace of steady runs at the LT1 heart rate; ride LT1 the power of steady rides at it; run LT2 Garmin, DFA-α1 0,5 and the last good step test; ride LT2 Garmin (critical speed and power are no rows, #4858); each row shows the method, its quality chip or the reason of an unknown value, "gilt" when its value is in effect, its values and its basis (runs, best efforts or test with their days, "vom" for Garmin)
- **WHEN** the athlete taps "Übernehmen" on a row that is not in effect
- **THEN** its values go through the existing adoption with `window_weeks`, which checks the shown value against the estimate of that window, with the confirmations, the threshold receipt and its undo; the steady sessions have no "Übernehmen", and changing the window reads the rows again.

#### Scenario: Notes from the recordings and the cited range (#3920)
- **WHEN** the FTP in effect exceeds the best 20-minute power of the last 90 days, or the run threshold pace is faster than the best 5 km pace of the same window
- **THEN** one muted line under that threshold row reads "20-min-Bestwert 241 W (90 T.) · Test empfohlen" or "5-km-Bestwert 4:38 /km (90 T.) · Test empfohlen"; without a recorded 20-minute or 5 km effort nothing is shown, and the line never says the value is wrong
- **WHEN** a chest-strap recording of the last 12 months exceeds the max HR in effect by at least 3 bpm
- **THEN** one muted line under Z5 of the heart-rate zones reads "Brustgurt 191 bpm am 14.09.2026"; optical recordings never count
- **THEN** the DFA-α1 LT2 row shows its heart rate with the cited limits of agreement "(−24/+16)" (Rogers et al. 2021, R76); the LT1 adoption and the step test show no range, and the Coach receives `unsupported_by_recent_effort`, `recorded_max_hr_above` and `range` with the same facts

#### Scenario: LT1 without a measured value or zones
- **WHEN** no first threshold is stored and the sport has no heart-rate, pace or power zones
- **THEN** "Aerob (LT1)" shows the fixed shares of LT2, and Analyse lists the same values as "Aerobe Schwelle (LT1)", as it does for a value from own sessions; saving or removing zones reloads the thresholds.

#### Scenario: Zone kinds
- **WHEN** a sport has power, pace or heart-rate zones in effect, including Garmin's zones for all sports
- **THEN** each kind lists its zones with name, range and percent basis and its source ("Lokal gespeichert", "Garmin, gilt für alle Sportarten"); a kind without zones shows the standard zones read-only as "Standardzonen" with "Anpassen" when its threshold is known, else "Noch keine Werte – Anlegen".

#### Scenario: Prefilled editor
- **WHEN** the athlete taps "Bearbeiten" or "Anlegen" on a zone kind
- **THEN** the existing editor opens under it with the threshold, maximum and limits in effect today (Garmin's zones for all sports included), or with the current FTP or threshold pace from the performance values and the standard limits when the kind has no zones; environment, valid-from date, "Gilt von Anfang an" and the removal of local zones stay available.

#### Scenario: Schwellen editor (#4524)
- **WHEN** the athlete taps "Bearbeiten" on the thresholds of a sport
- **THEN** the Schwellen editor opens there, prefilled with the values in effect: run LT1 HR, LT2 HR and LT2 pace (min/km), ride LT1 HR, LT2 HR and FTP; its edits mark the profile unsaved, the profile save sends the changed ones as `thresholds` and stores them from today in one transaction with the profile, and the editor closes; a refused value keeps it open with the error. No profile section holds the first LT1 field any more.

#### Scenario: Threshold receipt (#4524)
- **WHEN** the save changed thresholds
- **THEN** one receipt in Zonen & Schwellen reads like "LT2 174 bpm · HF-Zonen angepasst · Deckel bleibt 151 bpm · 3 übertragene Einheiten veraltet · wird an Intervals.icu übertragen" with "Rückgängig", which undoes the thresholds as one batch; own percent heart-rate zones of the sport (or none, read as the standard zones) follow the new LT2 with their stored percentages, the top percent at an own maximum, and an own local indoor set moves along by the same rule ("HF-Zonen (auch Indoor) angepasst"); Garmin's, a provider's or own bpm zones stay and get a line "HF-Zonen bleiben: Z2 ≤ 145 → 148, …" (limits scaled by new over old LT2 to whole bpm, the top at the maximum HR) with "Übernehmen", which the server computes again and joins to the same undo; a line "LT1 bleibt 151 bpm, jetzt 96 % der LT2 – prüfen?" appears for a sport with an own LT1 when the share leaves 75 to 95 % or LT2 moved 3 bpm or more, and LT1 never moves by itself. The cap line names the run easy cap before and after, the stale count the pushed run units whose steps resolve differently now, and the export note appears only for a consented field of a configured export.

#### Scenario: Waiting zone preview (#4525)
- **WHEN** a threshold change, also one over MCP, kept zones with a preview and the athlete opens Zonen & Schwellen
- **THEN** `GET /api/zones` names it in `threshold_previews`, recomputed from the stored state as "Übernehmen" computes it and only while the kept zones are unchanged, and the sport's page shows the same line with "Übernehmen", whose receipt has its own "Rückgängig"; a line the shown receipt already offers is not repeated

#### Scenario: Closed sections
- **WHEN** the athlete opens Profil, also with a stale-threshold warning
- **THEN** every section starts closed.

#### Scenario: Schlafziel and Coaching-Stil in Person (#4649)
- **WHEN** the athlete opens Person
- **THEN** it shows "Persönliches Schlafziel (Stunden)" (`sleep_target_hours`) and "Coaching-Stil" (`coaching_style`) beside the other personal fields, its one-line summary names a set Schlafziel and Coaching-Stil, and `PUT /api/profile` sends both exactly as before; no section "Quellen & Coach" exists.

Evidence: `public/settings.js::renderZoneOverview`, `public/settings.js::openZoneEditor`, `public/settings.js::renderZoneWarnings`, `public/settings.js::thresholdRows`, `public/performance-view.js::withFirstThresholds`, `public/index.html`; `tests/zone-overview.test.cjs`, `tests/analysis-presentation.test.cjs`, `e2e/zones-thresholds.spec.js`. Added evidence (#4524): `backend/athlete/threshold_change.py:ThresholdChange`, `public/settings.js::openThresholdEditor`, `public/settings.js::thresholdChanges`, `public/settings.js::showZoneReceipt`; `tests/test_threshold_change.py:test_own_percent_zones_follow_and_the_receipt_reads_as_approved`, `tests/test_threshold_change.py:test_each_heart_rate_zone_kind_moves_or_stays_by_its_rule`, `tests/test_threshold_change.py:test_taking_the_preview_over_joins_one_undo_with_the_threshold`, `tests/test_threshold_change.py:test_an_own_indoor_bpm_set_gets_a_preview_and_one_undo`, `tests/zone-overview.test.cjs`, `e2e/first-threshold-gps.spec.js`. Added evidence (#4525): `backend/athlete/threshold_change.py:ThresholdChange.pending_previews`, `backend/http_api/athlete_get.py:AthleteGetRoutes._zones`, `public/settings.js::thresholdPreviewBox`, `public/settings.js::zonePreviewLine`; `tests/test_mcp_writes.py:McpWriteTests.test_a_kept_zone_preview_waits_in_zonen_und_schwellen_until_taken_over`. Added evidence (#4649): `public/views.js::profileSummaries`; `tests/settings-hub.test.cjs`, `e2e/settings-hub.spec.js`. Added evidence (#4518): `backend/performance/threshold_estimates.py:ThresholdEstimates.read`, `backend/http_api/threshold_estimates_get.py:ThresholdEstimatesGetRoutes`, `public/settings.js::thresholdEstimateArea`, `public/settings.js::thresholdEstimateRow`; `tests/test_second_threshold_estimate.py:ThresholdEstimatesTests`, `tests/test_second_threshold_estimate.py:AdoptTests.test_the_shown_value_is_checked_against_the_window_it_was_shown_for`, `tests/test_first_threshold_estimate.py:AdoptFlowTests.test_an_adoption_checks_the_estimate_of_the_window_it_was_shown_for`, `tests/test_step_test.py:test_the_step_tests_of_a_window_are_the_paired_runs_oldest_first`, `tests/lt2-sources.test.cjs`, `e2e/lt2-sources.spec.js`.

### Requirement: Coach body entries

The Coach SHALL record the athlete's weight and body fat as Körper entries through the same entry service as the Körper dialogs, never in the profile (athlete decision, #3640). `save_body_entry` saves one day's value (`kind` `weight` or `body_fat`). It runs only in a turn started by the athlete's own message, under scope `local_body` and write-gate domain `body`.

#### Scenario: A new day's value
- **WHEN** the athlete states a weight or body fat for a day without an entry
- **THEN** the entry is saved, the turn shows a receipt with whole-turn undo, and Garmin Connect (and Wahoo for a weight) receive it after the turn commits.

#### Scenario: Changing or removing an entered value
- **WHEN** the call would replace (`replace: true`) or remove a day's entry
- **THEN** the write gate denies it for every MCP credential, because `replace` is a delete no pair names (`impact_not_confirmed`); a save without `replace` on such a day is refused (`body_entry_exists`).

#### Scenario: Skinfolds through the Coach
- **WHEN** the athlete states a 3-site skinfold measurement of a day or asks to remove one (#3959)
- **THEN** `save_skinfolds` saves it through the skinfold service with the dialog's validation, a day's existing measurement changes only with `replace: true` (a delete in `body`), the day's Garmin Connect body composition follows after the turn commits and nothing goes to Wahoo; skinfolds keep no change history, so such a turn has no turn undo.

#### Scenario: Undo
- **WHEN** the turn is undone
- **THEN** each day is put back as it was (the previous value, or no entry), the day is left pending for Garmin's next refresh and, for a weight, the Wahoo profile weight is left pending for Wahoo's next refresh; the undo itself writes to no provider.

Evidence: `backend/coach/athlete_record_tools.py:CoachAthleteRecordToolService._execute_body`, `backend/athlete/body_entry.py:BodyEntryHistory`, `backend/coach/write_gate.py:_removes_records`; `tests/test_coach_athlete_record_tools.py::test_the_body_tools_record_through_the_koerper_entries`, `tests/test_body_entry.py::test_each_change_is_recorded_and_undo_puts_the_day_back`.

### Requirement: Coach zone changes

The Coach SHALL change Zonen & Schwellen through the same use cases as its routes (#3949): `save_zones` saves zones (`save`) or adopts the LT1 estimate or a step test's LT1 (`adopt_first_threshold`) or an LT2 estimate (`adopt_lt2`). It runs only in a turn started by the athlete's own message, under scope `local_zones` and write-gate domain `profile`.

#### Scenario: Zones over MCP (#4525)
- **WHEN** a `full` MCP credential saves zones or adopts an estimate
- **THEN** `save_zones` runs as in the Coach, `replace: true` is denied, and a changed configuration whose metric is consented for export says "wird an Intervals.icu übertragen" (`export`).

#### Scenario: Ask the Coach to change zones
- **WHEN** the athlete asks the Coach to save zones, adopt a shown estimate or remove a local configuration
- **THEN** the Coach calls `save_zones` with the values it read, and the change appears in Zonen & Schwellen as a save there would.

#### Scenario: Save or adopt
- **WHEN** the athlete asks to save zones or to adopt a shown estimate
- **THEN** the route's validation and refusals apply unchanged (an estimate changed since it was read, a deviation over 5 % without `confirm_deviation`), and the turn shows a receipt with whole-turn undo; an adoption of an LT1 or LT2 goes through the threshold change use case (#4518) and its result carries that change's `threshold_receipt` (cap, hints, previews, export); an adoption already stored writes nothing and shows no receipt (`status: unchanged`).

#### Scenario: Replacing or removing
- **WHEN** the call would remove a configuration or replace a measured or self-entered value (`replace: true`)
- **THEN** the write gate denies it for every MCP credential, because `replace` is a delete no pair names (`impact_not_confirmed`); without `replace` such a value is refused as in the UI.

Evidence: `backend/coach/athlete_record_tools.py:CoachAthleteRecordToolService._execute_zones`, `backend/coach/write_gate.py:_removes_records`, `backend/athlete/zones.py:EXPORT_NOTE`, `tests/test_coach_athlete_record_tools.py:test_the_zone_tools_refuse_without_scope_or_action`, `tests/test_mcp_writes.py:McpWriteTests.test_zones_are_saved_and_tracked_and_a_replace_stays_in_the_app`; `tests/test_coach_tool_coverage.py:test_the_coach_saves_and_adopts_zones_like_the_zone_editor`.

### Requirement: Profile form save contract

A profile save SHALL send only the fields whose text differs from the values the form was rendered with, SHALL refuse to save before those values exist, and SHALL treat the save as confirmed only when every sent field comes back as text; otherwise the draft stays dirty with "Die Profilbestätigung ist unvollständig. Der Entwurf bleibt erhalten.".

#### Scenario: Form bounds
- **WHEN** the form validates a value
- **THEN** height is 50 to 250 cm, the first threshold 60 to 220 bpm or 40 to 100 %, and the sleep target 4 to 12 hours in quarter hours

#### Scenario: Body values
- **WHEN** the profile form is shown
- **THEN** it has no weight or body-fat field and the save sends no Garmin export; Körper enters both, and its entries reach Garmin through the body push (#3403, #3640)

#### Scenario: First threshold
- **WHEN** a measured value is saved, or an estimate is adopted with "Übernehmen"
- **THEN** the entry fields are cleared and the stored percent is shown; adopting over a measured value asks "Gemessenen Wert ersetzen?"; the saved value is the run LT1 from today (#4522), its profile fields show the run LT1 in effect, and a save that sends them unchanged stores nothing

#### Scenario: Whole-profile saves keep the LT1 (#4522)
- **WHEN** a cached client, the Coach or an undo of an older profile change writes the whole profile
- **THEN** the stored LT1 fields of the profile stay as they are, whatever the payload holds; only a changed `first_threshold_hr` or origin in a PATCH becomes a dated run LT1 (through the threshold change use case, #4524), and its response may add `first_threshold_hint`; the form sends `thresholds` instead and its response adds `threshold_receipt`; the undo of an older profile change whose LT1 differs from the profile's own puts that LT1 back as the run LT1 from today, unchecked

Evidence: `public/settings.js::determineChangedProfileFields`; `public/settings.js::profileSaveConfirmed`; `public/settings.js::adoptFirstThresholdPercent`; `public/index.html` (profile form). Tests: `tests/frontend-write-safety.test.cjs::profile save sends only the fields the athlete edited`; `tests/frontend-write-safety.test.cjs::a profile save sends no Garmin export and reports its own failure`; `e2e/body-analysis.spec.js::the profile holds no weight or body fat and Körper still enters both`; `tests/first-threshold-estimate.test.cjs::the form is clean again when the adopted value was its only edit`; `backend/athlete/profile.py:ProfileService.patch`; `tests/test_first_threshold_estimate.py:test_no_profile_save_or_restore_rewrites_the_first_threshold`; `tests/test_first_threshold_estimate.py:test_the_profile_put_route_stores_the_run_lt1_from_today`.

### Requirement: Zone save and removal

The zone editor SHALL save local zones with `PUT /api/zones` for a sport (ride, run, swim), a metric (power, heart rate, pace) and an environment (all or indoor), sending the threshold (not for pace), the maximum (heart rate only) and the upper limits as a list, from a valid-from date that is not in the future; "Gilt von Anfang an" is offered only for the first configuration. Removal SHALL send `PUT /api/zones/remove {key, confirmed: true}`.

#### Scenario: Receipt
- **WHEN** zones are saved or removed
- **THEN** "Lokale Zonen gespeichert" or "Lokale Zonen entfernt" is shown with "Rückgängig"; removal first asks "Lokale Zonen entfernen? Danach gelten wieder die Zonen des Anbieters."

Evidence: `public/settings.js::saveZones`; `public/settings.js::removeZones`; `public/settings.js::openZoneEditor`; `public/settings.js::showZoneReceipt`. Tests: `e2e/canonical-extensions.spec.js::local zones save with provider alternatives and undo`; `tests/zone-warnings.test.cjs::a stale threshold names value, source and age`.

### Requirement: Check-in change history and undo
Every check-in save that changes the day SHALL record one change of entity `checkin` keyed by the date (`create` for the first check-in of a day, else `update`), and undo SHALL restore the day including tag answers and day status.

#### Scenario: Unchanged save
- **WHEN** a save leaves the stored day unchanged
- **THEN** no change is recorded.

#### Scenario: Undo of the first check-in
- **WHEN** the change that created a day's check-in is undone
- **THEN** the row, its tag answers and its day status are removed.

#### Scenario: Undo of an overwrite
- **WHEN** a later save, a Coach clear or an illness-pause marker is undone
- **THEN** the cleared and overwritten fields return, and tags and day status are restored when the recorded state had them; an undo after the day changed again is refused.

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/athlete/checkins.py:CheckinService._write`
- `backend/athlete/checkins.py:CheckinService.add_illness_in_transaction`
- `backend/athlete/checkins.py:CheckinService.restore_in_transaction`
- `tests/test_athlete_checkins.py:test_coach_receipt_offers_undo_for_a_saved_check_in`
- `tests/test_athlete_checkins.py:test_create_update_and_clear_each_record_one_change`
- `tests/test_athlete_checkins.py:test_undo_is_rejected_when_the_day_changed_since`
- `tests/test_athlete_checkins.py:test_undo_of_a_coach_overwrite_restores_cleared_fields_and_tags`
- `tests/test_athlete_checkins.py:test_undo_of_a_first_check_in_removes_it_with_status_and_tags`
- `tests/test_athlete_checkins.py:test_unchanged_save_records_nothing`

### Requirement: Check-in illness in Garmin's lifestyle log
With a Garmin SDK login set up, a check-in that reports an illness SHALL log "yes" on the one illness behaviour the athlete already tracks in Garmin's lifestyle log, and removing the illness SHALL clear a day the app logged (athlete, 2026-12-07, #4802). The tracked list SHALL never change, and nothing else is written to the lifestyle log.

#### Scenario: Untracked behaviour
- **WHEN** Garmin has no single tracked illness behaviour
- **THEN** nothing is written and the diagnostics count the day as `not_tracked`.

#### Scenario: Waiting day
- **WHEN** the push fails, Garmin's pause holds or the change is an undo
- **THEN** the day stays pending and the next Garmin refresh writes it.

Evidence: `backend/sync/garmin_illness_push.py:GarminIllnessPushService`, `backend/athlete/checkins.py:CheckinService._write`; `tests/test_garmin_illness_push.py`.

### Requirement: Planned bedtime and Garmin's sleep times
The profile SHALL keep a planned bedtime (`planned_bedtime`, `HH:MM`) beside the sleep target and show "Aufstehen (berechnet)", the bedtime plus the target, only while both are set; the summary reads "Schlaf 22:30–06:30" (athlete decision B, #4802). With a Garmin SDK login set up, a change of either SHALL set Garmin's user-settings sleep times to them, never a recorded night.

#### Scenario: Days of their own
- **WHEN** a Garmin per-day sleep window differs from the previous default and from the times the app last sent
- **THEN** it stays, and the receipt line names how many days kept their own times.

#### Scenario: Empty bedtime
- **WHEN** the bedtime or the sleep target is empty
- **THEN** nothing is written to Garmin and the computed field is hidden.

Evidence: `backend/athlete/profile.py:planned_wake_time`, `backend/sync/garmin_sleep_push.py:GarminSleepPushService`; `tests/test_garmin_sleep_push.py`, `tests/test_athlete_profile.py:test_planned_bedtime_is_hh_mm_and_gives_the_wake_time`, `tests/settings-hub.test.cjs`.

### Requirement: Undo of equipment changes
Item saves, assignments and maintenance entries SHALL be undoable from the change history, and an undo SHALL be refused when a later state stands in its way.

#### Scenario: Item
- **WHEN** the creation of an item is undone
- **THEN** it is removed unless it is in use (409 "Die Ausrüstung wird bereits verwendet und bleibt erhalten."); undoing an edit restores the recorded fields, validates them like a save and stores the revision plus 1, and is refused after a later edit or when a parent no longer fits.

#### Scenario: Assignment and maintenance
- **WHEN** an assignment is undone
- **THEN** the earlier gear returns unless it no longer fits the activity (409 "Die frühere Ausrüstung passt nicht mehr zu dieser Aktivität (archiviert, unvollständig oder andere Sportart)."); undoing a maintenance entry removes it, and bringing one back needs its item (409 "Die Ausrüstung dieser Wartung ist nicht mehr vorhanden.").

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/athlete/equipment_history.py:EquipmentAssignmentHistory.restore_in_transaction`
- `backend/athlete/equipment_history.py:EquipmentItemHistory.restore_in_transaction`
- `backend/athlete/equipment_history.py:EquipmentMaintenanceHistory.restore_in_transaction`
- `tests/test_equipment_history.py:test_maintenance_is_recorded_and_its_undo_removes_the_entry`
- `tests/test_equipment_history.py:test_undo_is_refused_after_a_later_edit`
- `tests/test_equipment_history.py:test_undo_of_a_created_item_is_refused_once_it_is_used`
- `tests/test_equipment_history.py:test_undo_of_a_reassignment_is_refused_when_the_old_gear_is_archived`
- `tests/test_equipment_history.py:test_undo_of_a_removed_maintenance_entry_restores_it`
- `tests/test_equipment_history.py:test_undo_of_an_edit_restores_values_and_advances_the_revision`
