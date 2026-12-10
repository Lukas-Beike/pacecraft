# athlete-profile-and-checkins Specification

## Purpose

Describe the durable athlete profile and the athlete's own body entries: validation, partial updates, optimistic conflicts and local provenance. The capability keeps its original name; check-ins, activity feedback, equipment, thresholds and zones were removed with the training features (#4866).

## Requirements

### Requirement: AP1 Normalized durable profile and athlete-local dates
The system SHALL persist the known profile fields (name, goals, height, sex, birth year, coaching style, timezone, sleep target, energy goal) with normalized bounded text, validate explicit timezone changes and sleep targets, and use the saved athlete timezone for local-day behavior.

#### Scenario: Valid profile facts
- **WHEN** the athlete saves known facts
- **THEN** known values are trimmed and bounded to 4000 characters per field, unknown fields are ignored, and the normalized local profile is returned.

#### Scenario: Invalid timezone or sleep target
- **WHEN** an explicit save supplies an invalid IANA timezone or a nonfinite sleep target outside 4 through 12 hours
- **THEN** the save is rejected before replacing the stored profile.

#### Scenario: Sex and preferred body source
- **WHEN** the athlete saves `sex` (male, female or empty) or the preferred body source (Garmin or empty for automatic)
- **THEN** an explicit save rejects any other value and a non-strict read clears it.

#### Scenario: Missing or malformed stored profile
- **WHEN** no valid profile JSON is stored
- **THEN** profile reads return the implemented defaults; a non-strict legacy invalid timezone falls back to Europe/Berlin rather than requiring an empty database.

#### Scenario: Default values
- **WHEN** no profile is stored
- **THEN** every field is empty except `coaching_style` "Supportive, direct, and evidence-aware" and `timezone` (the `TZ` environment variable read at start, else "Europe/Berlin"). The field list is in docs/api-routes.md under `PUT /api/profile`.

#### Scenario: Number fields
- **WHEN** an explicit save changes `height_cm` or `sleep_target_hours`
- **THEN** the value (decimal comma allowed) must be finite and within 50 to 250 cm or 4 to 12 hours, else the save fails with 400 and the German bound message; a stored value that the save does not change is kept unvalidated.

#### Scenario: Local clock
- **WHEN** the athlete's "today" or "now" is needed
- **THEN** it is computed at that moment in the saved timezone (Europe/Berlin when the stored one is invalid, the system's local time when the timezone database cannot supply the zone), so the local date changes only at local midnight and a local time inside a daylight-saving gap is never produced.

#### Scenario: Calendar date parsing
- **WHEN** a stored or provider value is read as a calendar date
- **THEN** `YYYY-MM-DD` and ISO timestamps are accepted (the timestamp's own date is taken, no conversion) and other text is rejected; a tolerant read of legacy text falls back to its first ten characters.

#### Scenario: Retired profile fields
- **WHEN** a database restored from an older backup still carries training fields in its profile (sports, availability, equipment, preferences, thresholds, bedtime, location)
- **THEN** schema v36 removes them from the stored profile, and profile reads and saves ignore any that remain.

Evidence: `backend/athlete/clock.py:AthleteLocalClock`, `backend/athlete/local_date.py:LocalDate.parse`, `backend/athlete/local_date.py:iso_date_prefix`, `backend/athlete/profile.py:DEFAULT_PROFILE`, `backend/athlete/profile.py:normalize_profile`, `backend/athlete/profile.py:ProfileService.get_from_db`, `backend/athlete/profile.py:timezone_name`; `tests/test_athlete_clock.py:test_invalid_profile_timezone_uses_existing_default`, `tests/test_athlete_clock.py:test_local_date_advances_across_dst_midnight`, `tests/test_athlete_clock.py:test_local_date_is_stable_across_utc_midnight`, `tests/test_athlete_clock.py:test_local_time_skips_dst_gap`, `tests/test_athlete_clock.py:test_timezone_lookup_failure_falls_back_to_system_local_time`, `tests/test_athlete_profile.py:test_known_values_are_stringified_trimmed_and_limited`, `tests/test_athlete_profile.py:test_preferred_sources_accept_known_providers_only`, `tests/test_athlete_profile.py:test_sex_is_male_female_or_unset_and_rejects_unknown_only_when_strict`, `tests/test_athlete_profile.py:test_strict_number_fields_reject_text_and_out_of_range_values`, `tests/test_athlete_profile.py:test_timezone_name_raises_exact_strict_error`, `tests/test_athlete_profile.py:test_unknown_fields_are_ignored`, `tests/test_athlete_profile_service.py:test_get_returns_default_for_missing_or_malformed_payload`, `tests/test_local_date.py:test_iso_date_prefix_parses_dates_timestamps_and_legacy_values`.

### Requirement: AP2 Partial profile edits and optimistic Coach conflicts
The system SHALL preserve unsubmitted profile fields on the profile patch API and require exact expected field values for a Coach batch, with atomic rejection of stale or invalid batches.

#### Scenario: Profile patch
- **WHEN** `/api/profile` receives a valid partial update such as height only
- **THEN** it merges against the profile read in the transaction and preserves saved names, goals and other omitted fields.

#### Scenario: Weight and body fat are no profile fields
- **WHEN** a profile save or a Coach `update_profile` names `weight_kg` or `body_fat_pct`
- **THEN** the save keeps the stored values and adds no history entry for them, and the Coach batch is rejected as invalid; Körper enters both (athlete decision, #3640).

#### Scenario: Coach partial update
- **WHEN** `update_profile` supplies distinct known fields with their current expected values and local-profile authority
- **THEN** only those fields change and the receipt identifies the fields stored locally.

#### Scenario: Later-field conflict
- **WHEN** any expected value differs, a field is unknown/duplicated, or operation/scope authorization is missing
- **THEN** the whole Coach batch is rejected without applying earlier fields.

Evidence: `backend/athlete/profile.py:ProfileService.patch`; `backend/http_api/athlete_put.py:AthletePutRoutes.routes`; `backend/coach/profile_update.py:CoachProfileUpdateService.apply`; `tests/test_athlete_profile_service.py:test_patch_with_only_height_keeps_name_and_normalizes_changed_field`, `tests/test_athlete_profile_service.py:test_patch_keeps_the_stored_weight_and_body_fat_as_data`; `tests/test_coach_profile_update.py:test_weight_and_body_fat_are_not_profile_fields_for_the_coach`, `tests/test_coach_profile_update.py:test_valid_batch_saves_only_selected_fields`, `tests/test_coach_profile_update.py:test_later_field_conflict_aborts_entire_batch`, `tests/test_coach_profile_update.py:test_authorization_precedes_profile_read_and_write`.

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

### Requirement: Profile form save contract

A profile save SHALL send only the fields whose text differs from the values the form was rendered with, SHALL refuse to save before those values exist, and SHALL treat the save as confirmed only when every sent field comes back as text; otherwise the draft stays dirty with "Die Profilbestätigung ist unvollständig. Der Entwurf bleibt erhalten.".

#### Scenario: Form bounds
- **WHEN** the form validates a value
- **THEN** height is 50 to 250 cm and the sleep target 4 to 12 hours in quarter hours

#### Scenario: Body values
- **WHEN** the profile form is shown
- **THEN** it has no weight or body-fat field and the save sends no Garmin export; Körper enters both, and its entries reach Garmin through the body push (#3403, #3640)

Evidence: `public/settings.js::determineChangedProfileFields`, `public/settings.js::profileSaveConfirmed`, `public/index.html` (profile form), `backend/athlete/profile.py:ProfileService.patch`; `tests/frontend-write-safety.test.cjs::profile save sends only the fields the athlete edited`; `tests/frontend-write-safety.test.cjs::a profile save sends no Garmin export and reports its own failure`.
