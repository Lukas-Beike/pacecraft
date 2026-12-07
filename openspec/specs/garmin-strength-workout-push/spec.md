# garmin-strength-workout-push Specification

## Purpose
Send planned strength and run units to the athlete's Garmin watch as structured workouts, only on explicit athlete action and without blank or altered steps.

## Requirements

### Requirement: Garmin exercise resolution
Each strength exercise SHALL resolve to one Garmin catalogue exercise before export: its explicit `garmin_exercise` name or stored pair first, then a catalogue name the athlete confirmed for the same exercise name in another active unit or template, then the exercise name, then a fixed German/English alias list. An explicit unknown name SHALL be rejected on save with `invalid_strength_structure` and catalogue suggestions; a valid one SHALL be stored with its category/exercise pair.

#### Scenario: Explicit catalogue name
- **WHEN** a strength unit is saved with `garmin_exercise` "barbell back squat"
- **THEN** the stored exercise carries `garmin_exercise` "Barbell Back Squat" and the pair SQUAT/BARBELL_BACK_SQUAT, always derived from the catalogue on write and never taken from the request; a remote reconcile drops only a stored mapping the catalogue no longer knows and keeps the structure.

#### Scenario: Catalogue rename of a stored exercise
- **WHEN** a later catalogue no longer knows the stored `garmin_exercise` name of a saved unit
- **THEN** the stored name stays valid with its stored pair, so the unit stays pushable instead of `no_structure`; a request that sends an unknown name is still rejected.

#### Scenario: Category-only catalogue entry
- **WHEN** a catalogue entry has no exercise (category only, such as "Calf Raise"), or a stored or remembered pair is not a named pair of the current catalogue
- **THEN** it is never resolved, suggested or sent, because Garmin keeps it as a blank step; the unit is `unmapped` and asks for a new pairing (#4796).

#### Scenario: Confirmed once, remembered
- **WHEN** the athlete picks a catalogue exercise for one unit's exercise through the calendar or the Coach
- **THEN** the same exercise name in other active units and templates resolves to it without asking again; the newest confirmation wins and deleted or archived units do not count.

#### Scenario: Unmatched exercise
- **WHEN** an exercise matches neither field, name nor alias at export
- **THEN** that unit is not uploaded and its result names the exercise with up to five catalogue suggestions.

Detailed contract (matching): names are compared after Unicode decomposition, case folding, removal of accents and collapsing of spaces. After the exact catalogue name, the exercise name is matched in three loose steps: ignoring spaces, hyphens and a plural "s" of words longer than three letters; through the fixed alias list; as the single catalogue entry that contains every word of the name with the fewest words ("Pull Face" finds "Face Pull", "Row" stays open). Suggestions are up to five catalogue names containing a word of the text over two letters, the longest word first.

Evidence: `backend/providers/garmin_strength_workout.py:resolve_exercise`, `backend/providers/garmin_strength_workout.py:_loose_match`, `backend/providers/garmin_strength_workout.py:suggestions`, `tests/test_garmin_strength_push.py:test_word_fallback_needs_one_closest_entry`, `tests/test_garmin_strength_push.py:test_every_alias_names_a_catalogue_exercise`, `backend/planning/exercise_mappings.py:remembered_exercises`, `backend/planning/strength_structure.py`; `tests/test_garmin_strength_push.py` (MappingTests, StructureTests), `tests/test_planning_push_state.py:test_a_confirmed_exercise_is_remembered_for_other_units`.

### Requirement: Explicit Garmin strength push
A strength or run planned unit SHALL reach Garmin only through an explicit `plan_push` job for provider `garmin` with the preview payload hash. Each unit SHALL be validated and mapped locally before any remote call, become one strength workout (a repeat group per exercise, a warm-up group before it when the exercise has warm-up sets, weight sent in kilograms, relative load as note, timed rest) and be scheduled on its date. Ids SHALL be stored in `remote_links`.

#### Scenario: First push
- **WHEN** a future, active strength unit with a resolvable structure is pushed
- **THEN** the workout is uploaded, read back, scheduled on the unit's date, and the workout and schedule ids are linked to the unit.

#### Scenario: Repeated push
- **WHEN** a linked unit is pushed again after a change or move
- **THEN** the same Garmin workout is updated, its own schedule is replaced by one on the current date, and a workout missing at Garmin is uploaded again after its old schedule and workout are unscheduled and deleted.

#### Scenario: Weight unit
- **WHEN** a set with 40 kg is exported
- **THEN** the step carries `weightValue` 40.0 with the kilogram unit, and units sent in an earlier form show as changed so the athlete can send them again.

#### Scenario: Coach request
- **WHEN** a Schreibend MCP call sends units or explicitly removes a workout (`push_strength_to_garmin`)
- **THEN** the same job is queued without a card, with the payload hashes stored when the request ran, within the call's bounds (see coach-tool-authority CA5, CA16); an explicit removal is queued the same way, not on a card (athlete, 2026-12-07, #2342).

#### Scenario: Run unit
- **WHEN** a future, active run unit with step text is pushed
- **THEN** a running workout is uploaded from its step text, the heart-rate cap as bpm and percent and zone targets resolved into absolute watts, bpm or m/s from one snapshot of the athlete's run zones per push run, read back, compared step by step with the sent one, scheduled on the unit's date and linked; a changed read-back deletes the new workout or unschedules the updated one and fails the unit.

#### Scenario: Rejected locally
- **WHEN** a unit is stale, deleted, archived, in the past, 14 or more days ahead (the Garmin horizon of today and the next 13 days, athlete decision 2026-12-01, #4456: "Garmin bekommt nur die nächsten 14 Tage."; the calendar offers no Garmin sync for it and a full MCP credential's send naming it is refused before anything is queued), neither strength nor run, has no structure, or is a run unit with a relative target and no reference value, a ramp or another target the document cannot express (that unit alone fails, naming the reason)
- **THEN** it is reported as conflict or error and no Garmin login or write happens for it.

#### Scenario: Whole job refused
- **WHEN** the job asks for `repair`, Garmin is not configured, the Garmin sync lock is not free within 30 seconds, or no SDK login is available (fixture mode, no SDK credentials or tokens, the Personal API key only, or a latest refresh that skipped the SDK login)
- **THEN** the job fails with 400 `invalid_job_request`, 409 `not_configured`, 409 `garmin_busy` or 409 `garmin_sdk_required` ("Garmin-Workouts brauchen die Garmin-Anmeldung (SDK); die Personal API kann nicht schreiben."), and `garmin_sdk_required` is never retried automatically. The Coach's Garmin push is refused with the same reason before a job is queued.

#### Scenario: Run stopped
- **WHEN** an entry stopped the run
- **THEN** every later entry fails with "Nicht gesendet: Der Lauf wurde nach einem Garmin-Fehler beendet."

Detailed contract (result): the job result is `{ok, status, results, failed_object_ids, retry_scope}` with `status` `ok`, `partial` (some entries failed) or `error` (all failed). Each result has the `library_workout_id` and a `status`: `synced` (with `remote_id` and `date`, or `action: "removed"`), `already_synced` (a removal with no link left), `conflict` ("Einheit nicht gefunden", "Seit der Vorschau geändert") or `error` with a fixed message. A link stores the workout id as remote id and the schedule id as external id.

Detailed contract (document): `workoutName` has at most 80 characters (default "Krafteinheit") and `description` at most 1000; the sport is strength training (type id 5) in one segment. Each exercise is a repeat group (iterations = sets) with one step of end condition `reps`, or `time` in seconds for a hold (#4453), two such steps noted "links" and "rechts" for a per-side exercise (its warm-up group too), the catalogue `category` and `exerciseName`, and a `rest` step of end condition `time` when a rest is set; a warm-up group of step type `warmup` precedes it when warm-up sets exist. `weightValue` is sent only above 0 kg with the unit `{unitId: 8, unitKey: "kilogram", factor: 1000.0}`; the step note is "<n> % 1RM", "RPE <n>" or "<n> RIR" plus the exercise note, at most 100 characters. The document version (2) is part of the pushed fingerprint, the SHA-256 of name, date, normalized exercises, that version and, once every exercise resolves, the resolved (category, exercise) pair of each exercise, remembered picks included, so another remembered pick marks a pushed unit as changed. A reps exercise without a side keeps its earlier document exactly. The read-back of a strength workout must keep each exercise step's type, category, exercise, end condition (reps or time) and its amount, the sets of its repeat group and the weight in kilograms rounded to 0.1 (pounds converted; a weight read back in an unknown unit is not compared, a dropped weight is a mismatch).

Detailed contract (run document): the sport is running (type id 1) in one segment; `workoutName` has at most 80 characters (default "Lauf") and `description` at most 1000, starting with "Pacecraft" and the unit's own text. Warm-up and cool-down steps follow their block header, a repeated block is a repeat group, and a step ends by time or distance. The run fingerprint is the SHA-256 of name, date, description, target, heart-rate cap and the run document version (1), so it does not follow later changes of the athlete's thresholds; instead a successful run push records a digest of the run steps Garmin acts on (key `garmin_run_sent:<unit id>`), and a linked run unit whose steps resolve differently from the athlete's current run zones counts as changed (a run pushed before the digest existed, or one whose document cannot be built now, is not flagged). A run unit with a heart-rate cap but no known threshold heart rate is refused before any write. A run unit whose text has no steps or a step Garmin can never take (a ramp, a pace unit other than /km or /mi) is not offered for Garmin, and its linked workout is an orphan; targets that need the athlete's references are checked when the push runs.

#### Scenario: Remove the Garmin copy from the unit card
- **WHEN** the athlete opens an upcoming planned unit that has a Garmin copy and taps "Aus Garmin entfernen"
- **THEN** a confirmation card names the unit and says it stays in Pacecraft; "Entfernen" runs the athlete's own Garmin `plan_push` job with a `remove` entry for the unit (the removal path of the week sync) and "Abbrechen" sends nothing; nothing else is written to Garmin or elsewhere.

Evidence: `backend/sync/garmin_strength_push.py`, `backend/sync/jobs.py`, `backend/sync/executor.py:GarminJobAdapter`, `backend/providers/garmin_strength_workout.py:strength_workout`, `backend/providers/garmin_strength_workout.py:PAYLOAD_VERSION`, `backend/planning/push_state.py:garmin_fingerprint`, `backend/providers/garmin_run_workout.py:run_workout`, `backend/planning/run_lthr.py:RunLthr.zones_resolver`, `backend/sync/refresh.py:sync_job_error_class`; `backend/sync/plan_commands.py:PlanPushCommandService.enqueue`, `backend/sync/garmin_personal_status.py:sdk_write_ready`, `backend/sync/garmin_projection_service.py:GarminProjectionService.public_state`, `tests/test_garmin_strength_push.py` (PushTests, RunPushTests, JobValidationTests), `tests/test_sync_plan_commands.py`, `e2e/unit-editor.spec.js::@responsive Aus Garmin entfernen asks first and removes only the Garmin copy`, `tests/test_garmin_personal_key_status.py:SdkWriteReadyTests`, `tests/test_garmin_canonical_reads.py:test_workouts_can_be_written_with_an_sdk_login_only`, `tests/test_garmin_payload_version_guard.py:test_document_changes_come_with_a_payload_version_bump`, `tests/test_sync_job_outcomes.py:test_a_garmin_sdk_requirement_is_final_and_never_requeued`.

### Requirement: Calendar sync button
Each calendar week SHALL show one sync button, "Woche synchronisieren", while a future, not yet completed unit of that week still needs a push to a configured provider, or a leftover of that week waits for removal. Intervals.icu waits only for an indoor or virtual ride unit that is local, failed or has another event category (#2419). Garmin waits when a strength unit with a valid structure, or a run unit with step text, differs from the pushed one. Planned unit cards SHALL carry no sync button.

#### Scenario: Pending structured strength unit
- **WHEN** a future strength unit with a structure is not pushed to Garmin in its current version
- **THEN** its week shows "Woche synchronisieren", and a click queues the week's `plan_push` jobs of the providers that wait, Intervals.icu last, each entry with its current payload hash and at most 28 entries per job.

#### Scenario: Intervals.icu receives indoor rides only
- **WHEN** a run, strength, outdoor ride and indoor or virtual ride unit are selected for Intervals.icu
- **THEN** only the indoor or virtual ride is written (type `VirtualRide`, category `WORKOUT`); the others get the per-unit result `skipped` ("Geht nicht an Intervals.icu: nur Indoor-Radeinheiten") without a remote write and without failing the job, and an event the app wrote earlier for such a unit stays untouched; the events of deleted or replaced units are still removed.

#### Scenario: Garmin blocked
- **WHEN** a future strength unit has no valid structure, an exercise has no Garmin match, or a run unit's text has no steps
- **THEN** no Garmin push is offered and the card says why; an unmatched exercise lists up to five catalogue suggestions that save the choice for the unit, and the Coach can structure or map it.

#### Scenario: Personal API key only
- **WHEN** Garmin is configured by the Personal API key without an SDK login, or the latest refresh skipped it, and a future strength or run unit waits for Garmin
- **THEN** no Garmin push, week job or leftover removal is offered, the card says "Garmin-Anmeldung nötig", and the Coach's Garmin push fails with `garmin_sdk_required` before a job is queued.

#### Scenario: Nothing pending
- **WHEN** every unit of a week is synced everywhere, in a sync conflict, in the past, already matched to a recorded activity, or waits only for a provider that is not configured, and no leftover belongs to the week
- **THEN** the week shows no sync button.

#### Scenario: Leftovers without a pending unit
- **WHEN** a provider has leftovers and no visible upcoming unit waits for that provider
- **THEN** the visible unit nearest to today carries them, so the calendar can always offer the removal; a deleted or archived unit never carries them.

Detailed contract: each listed planned unit carries `payload_hash` (the hash the `plan_push` job checks), `push_pending` (per provider; Intervals.icu: always false for a run, strength or outdoor ride unit, else state local, sync_error or remote_missing, or another event category; Garmin: present only for a pushable strength or run unit, true when the pushed fingerprint differs or, for a run, its steps resolve differently from the pushed ones (#2546); the calendar offers it only while the Garmin state's `can_write_workouts` is not false), `push_blocked` (strength units only: `{garmin: "no_structure" | "unmapped"}` or empty; a run unit whose text has no steps gets no Garmin entry at all), `push_unmapped` (per unmapped exercise its `index`, `name` and up to five `suggestions`) and `push_cleanup` (per provider the leftovers its sync removes: `id`, `name`, `date`, and for Intervals.icu the `hash`).

Evidence: `backend/planning/push_state.py`, `backend/planning/push_state.py:attach_push_state`, `backend/planning/push_state.py:skips_intervals`, `backend/sync/selected.py:SelectedWorkoutSyncService`, `backend/planning/push_state.py:_carry_unclaimed_cleanup`, `backend/planning/planned_unit_service.py:PlannedUnitService.list`, `backend/http_api/planned_unit_focus_post.py`, `public/plan-views.js:plannedPushTargets`, `public/plan-views.js:plannedWeekSyncJobs`, `public/plan-views.js:plannedWeekSyncButton`, `public/plan-views.js:plannedGarminBlocked`, `public/plan-views.js:plannedGarminSdkRequired`; `tests/test_planning_push_state.py`, `tests/test_planning_push_state.py:test_a_changed_remembered_exercise_marks_the_pushed_unit_changed`, `tests/test_planning_push_state.py:test_leftovers_ride_on_a_unit_even_when_no_provider_waits`, `tests/test_planning_push_state.py:test_a_deleted_unit_nearest_today_never_carries_the_leftovers`, `tests/plan-views-sync-button.test.cjs`, `tests/test_planning_push_state.py:test_only_indoor_and_virtual_rides_wait_for_intervals`, `tests/test_planning_push_state.py:test_a_resync_id_offers_a_pushed_run_to_garmin_only`, `backend/planning/run_lthr.py:RunLthr.resync`, `tests/test_garmin_strength_push.py:test_a_threshold_move_marks_a_pushed_relative_run_pending_until_resent`, `tests/test_sync_selected.py:test_only_indoor_rides_reach_intervals_and_a_skip_is_no_failure`, `e2e/calendar-week-sync.spec.js`, `e2e/planned-sync-button.spec.js`.

### Requirement: Safe Garmin write outcomes
A saved workout whose steps differ from the sent ones SHALL be deleted when just created, or unscheduled when updated, and reported. Apart from the removal of past workouts after a refresh, removal SHALL happen only for a `remove` entry, which the job contract accepts for Garmin and Wahoo and refuses for Intervals.icu, and SHALL delete only the linked workout and schedule. A non-client remote failure SHALL stop the remaining units; messages SHALL never contain Garmin's response text.

#### Scenario: Garmin blanks an exercise
- **WHEN** the read-back workout lacks a sent exercise name
- **THEN** the new workout is deleted, nothing is scheduled and the unit fails with a verification error.

#### Scenario: Garmin changes a value
- **WHEN** the read-back strength workout differs in end condition, reps or seconds, sets or weight (kg) from the sent one
- **THEN** it is handled like a blanked exercise: deleted when new, unscheduled when updated, and the unit fails with the verification error.

#### Scenario: Schedule id missing
- **WHEN** Garmin confirms the schedule without an id and the calendar lookup for that workout and day finds none
- **THEN** the unit fails as unconfirmed, its link keeps no payload hash, and it is not reported as synced.

#### Scenario: Retry after an unconfirmed schedule
- **WHEN** a linked workout has no schedule id and its day already holds a schedule of that workout
- **THEN** the push reuses that schedule instead of scheduling a second one.

#### Scenario: Explicit removal
- **WHEN** a job entry carries `remove: true` for a linked unit
- **THEN** only its schedule and workout are deleted and the link is dropped; unrelated Garmin calendar items stay.

#### Scenario: Entry rejected by Garmin
- **WHEN** Garmin answers 4xx other than 401, 408 and 429 for one entry
- **THEN** only that entry fails with "Garmin hat das Workout abgelehnt (HTTP <status>)." and the next entries are still sent.

#### Scenario: Garmin outage
- **WHEN** Garmin answers a server error, throttling or authentication failure
- **THEN** that unit fails with a fixed message and the remaining units are not attempted.

Evidence: `backend/sync/garmin_strength_push.py`, `backend/providers/garmin_strength_workout.py:exercise_steps_match`, `backend/sync/jobs.py:_normalize_plan_push_entry`; `tests/test_garmin_strength_push.py:test_a_changed_read_back_is_never_scheduled`, `tests/test_garmin_strength_push.py:test_a_schedule_without_id_is_reused_by_the_retry`, `tests/test_garmin_strength_push.py`, `tests/test_sync_jobs.py:test_plan_push_normalizes_entries_reason_and_repair`.

### Requirement: Garmin leftovers are removed by the explicit sync
A link of provider `garmin` whose planned unit is missing, tombstoned, archived, deleted, neither a strength nor a run unit any more, or no longer pushable SHALL count as an orphan. The explicit Garmin job SHALL carry up to 20 orphans as `remove` entries, the week sync button and Coach cards SHALL remove or list them ("Wird bei Garmin entfernt"); nothing else SHALL be removed outside an explicit sync, and a Garmin workout without a link SHALL never be touched.

#### Scenario: Unpushable or unreadable unit
- **WHEN** a linked strength unit has no valid structure or an exercise without a Garmin match, a linked run unit's text has no steps, or its stored payload cannot be read
- **THEN** the first is an orphan, because it can no longer replace its pushed workout; the second is not, because a damaged unit is not a deleted one.

#### Scenario: Kept link and marker
- **WHEN** the creation of a unit is undone, or a workout is sent
- **THEN** the unit's Garmin link stays so the workout remains removable, and the workout description starts with "Pacecraft".

#### Scenario: Replaced unit
- **WHEN** a unit was replaced by a new unit and the new unit is synced to Garmin
- **THEN** the job also unschedules and deletes the old unit's linked workout, drops its link and schedules the new workout once.

#### Scenario: Failed removal
- **WHEN** Garmin refuses an orphan's removal
- **THEN** the job reports the failure, the link stays and the next sync lists the orphan again.

#### Scenario: Foreign workout
- **WHEN** the Garmin calendar holds a workout this app did not send
- **THEN** no orphan removal reads, changes or deletes it.

Detailed contract: an orphan belongs to the week button of its day; an undated or earlier one to the current week, a later one beyond the shown weeks to the last shown week. The week sends its leftovers in jobs of their own, so a leftover that cannot be removed never fails a unit.

Evidence: `backend/planning/garmin_orphans.py`, `backend/planning/push_state.py:attach_push_state`, `backend/coach/proposal_creation.py:_approved_garmin_arguments`, `backend/db/remote_links.py:RemoteLinkRepository.delete_for_entity`, `public/plan-views.js:plannedLeftoversByWeek`; `tests/test_garmin_strength_push.py` (PushTests orphan tests, RunPushTests `test_a_deleted_run_unit_is_an_orphan_and_a_valid_one_is_not`, `test_a_linked_unit_that_became_unpushable_is_an_orphan`, `test_a_unit_with_an_unreadable_payload_is_no_orphan`), `tests/plan-views-sync-button.test.cjs`, `tests/test_sync_jobs.py:test_one_stored_item_keeps_a_failure_among_several_results`.

### Requirement: Past Garmin workouts are removed after a refresh
After each Garmin `refresh` job, the system SHALL unschedule and delete the linked workout of every unit dated before the athlete's local today or gone or moved past the Garmin horizon, and drop its link, at most 20 per refresh, without a request (athlete decisions 2026-11-11, 2026-12-01). It SHALL touch only linked ids, never a recorded activity or an unlinked workout, SHALL try no SDK login the latest refresh could not make, and SHALL never change the refresh result.

#### Scenario: Day passed
- **WHEN** a Garmin refresh finishes and a linked unit's day lies before today
- **THEN** its workout is unscheduled and deleted at Garmin and its link is dropped, while today's linked workout stays.

#### Scenario: Unit gone or moved past the horizon
- **WHEN** a Garmin refresh finishes and a linked unit from today on was deleted, archived, tombstoned or deleted for good, or now lies 14 or more days ahead
- **THEN** after the past ones (oldest first) its workout is unscheduled and deleted at Garmin, nearest day first, and its link is dropped (#4456); a unit inside the horizon, a live unit that only became unsendable and a workout without a link stay.

#### Scenario: Garmin failure
- **WHEN** Garmin answers the removal with a server error, or the Garmin login is busy
- **THEN** the refresh is unaffected, a server error stops the run, and every link stays for the next refresh.

#### Scenario: Refused workout
- **WHEN** Garmin refuses one workout's deletion with a client error
- **THEN** its link stays for the next refresh and the other past workouts are still removed; one refresh makes at most 40 removal attempts.

#### Scenario: One-time removal of the app's unlinked old workouts
- **WHEN** a Garmin refresh finishes and the one-time removal (athlete decision 2026-11-12, #2373) has not finished yet
- **THEN** the strength workouts of the Garmin library whose description starts with the app's marker line "Pacecraft", that no stored unit dated today or later links and that no day from today through 90 days ahead schedules are deleted, together with any link to them; workouts without the marker (the athlete's own and Intervals.icu copies), other sports, upcoming and scheduled ones stay. It reads at most 40 workouts and removes at most 20 per refresh, remembers the ids read as not the app's and those Garmin refused to delete, keeps that progress through a Garmin outage, and once a pass reaches the end of the list it never runs again.

#### Scenario: Every run is visible
- **WHEN** a Garmin refresh finishes
- **THEN** a removal run logs `garmin_past_workouts_removed` with its count, zero included, or `garmin_past_workout_removal_failed`, and stores its time, its outcome, the running total of removals and the linked workouts it left (past days and gone or later units); a refresh whose SDK login was skipped logs `garmin_past_workout_removal_skipped`, stores the outcome `skipped` and makes no Garmin call; the diagnostics section `garmin_past_workout_removal` reports only these counts, the outcome and the last run time (#2408).

Evidence: `backend/sync/garmin_strength_push.py:GarminStrengthPushService.remove_past`, `backend/sync/garmin_strength_push.py:GarminStrengthPushService._remove_unlinked`, `backend/sync/executor.py:GarminJobAdapter`, `backend/diagnostics/plan_sync.py:summarize_garmin_removal`; `backend/planning/garmin_orphans.py:removable_after_refresh`; `tests/test_garmin_strength_push.py:PastWorkoutRemovalTests` (including `test_a_linked_run_workout_of_a_past_day_is_removed`, `test_a_refresh_removes_upcoming_workouts_of_gone_or_later_units`), `tests/test_diagnostic_plan_sync.py:GarminRemovalDiagnosticsTests`.

### Requirement: Units inside the horizon are sent automatically after a refresh
After each Garmin `refresh` job and its removal, the system SHALL send the strength and run units Garmin waits for (the calendar's push state) inside the 14-day horizon through the explicit push, nearest day first, at most 7 per refresh and 28 per local day (athlete decision 2026-12-01, #4456). It SHALL never fail the refresh and SHALL store counts only.

#### Scenario: Bounds
- **WHEN** nine units wait and none was sent today
- **THEN** a refresh sends the nearest seven, counts two as left for the budget, and the next refresh sends the other two; a day that already sent 28 sends none.

#### Scenario: Units that wait
- **WHEN** a unit is flagged by a plan check for an illness (`illness_hard`), lies within the 5 days of a reported illness, was completed today by a recorded activity, was removed with an explicit Garmin removal while still sendable, has failed twice today, keeps failing on several days (it waits 1, 2, 4 ... days), or cannot be sent (no structure, unmapped exercise)
- **THEN** it is not sent and counted by reason; the units with fewer failed attempts today go first, then the nearest day, and a unit a local check refuses uses none of the run's sends; any explicit send (week sync, Coach or MCP) ends a removal in the transaction that completes it, and the marks of units gone from today on are dropped.

#### Scenario: Deleted in Garmin Connect
- **WHEN** the automatic send finds a linked workout missing at Garmin
- **THEN** its schedule is unscheduled, its link dropped and the unit left off the automatic send; nothing is uploaded again.

#### Scenario: Lost upload answer
- **WHEN** a unit without a link is sent, automatically or explicitly
- **THEN** the push first looks among the unlinked library workouts of the same name and sport (at most 3 read) for one whose description ends with the unit's token line `pacecraft:<unit id>` (a listed description is used at once, else the newest are read first), and links and updates it instead of uploading a second workout.

#### Scenario: Diagnostics
- **WHEN** the diagnostics report is generated
- **THEN** `garmin_auto_send` shows the last run's time and outcome, sends by kind (created, updated, reconciled, left off, failed), the units left by reason, today's sends and the number of units removed on purpose; never ids or names.

Evidence: `backend/sync/garmin_strength_push.py:GarminStrengthPushService.auto_send`, `backend/sync/garmin_strength_push.py:GarminStrengthPushService._reconcile`, `backend/sync/executor.py:GarminJobAdapter`, `backend/sync/garmin_wiring.py:build_garmin`, `backend/diagnostics/plan_sync.py:summarize_garmin_auto_send`; `tests/test_garmin_strength_push.py:AutoSendTests`, `tests/test_diagnostic_report.py:test_report_shape_counts_redaction_and_privacy`, `tests/test_prod_checks.py`.

### Requirement: One-time clean-up of the app's own surplus Garmin workouts
The Garmin card SHALL let the athlete check the app's own Garmin workouts and remove exactly the surplus of one check after an explicit confirmation, in the app only (athlete decisions 2026-12-01, #4456). Only workouts whose description starts with "Pacecraft" SHALL ever be removed.

#### Scenario: Check
- **WHEN** the athlete presses "Eigene Workouts prüfen"
- **THEN** a Garmin refresh is queued, after which the library and the calendar (a year back to 90 days ahead, in slices of at most 90 days) are read without any write, at most 60 workout details per refresh and the check goes on with the next refreshes (workouts whose listed description shows the marker first; ids read as not the app's are remembered), and the card shows counts only (a check with a capped library list or a refused read shows "Nicht alles gelesen · erneut prüfen" instead of clean): the planned units, the surplus split into vergangen, doppelt and ohne Einheit, and workouts without the marker that look like Intervals.icu uploads of the same units with the hint to switch off that upload; the one linked workout per live unit inside the horizon, and an unlinked own workout of a unit inside the horizon that has none (the next send takes it), are not surplus.

#### Scenario: Confirm
- **WHEN** the athlete presses "N entfernen" for a check younger than 24 hours
- **THEN** exactly that check's workouts are confirmed and the check is used up; another or older check is refused ("Diese Prüfung ist nicht mehr gültig; bitte neu prüfen.") and a second confirmation while one runs is refused ("Die Bereinigung läuft noch."), unless the running one made no progress for 24 hours: then a new check runs and its confirmation replaces it. "Abbrechen" stops a running clean-up; the workouts not handled yet stay.

#### Scenario: Clean-up
- **WHEN** a Garmin refresh runs with confirmed workouts left
- **THEN** at most 20 are handled, each read again and kept when it is gone, not the app's or the linked workout of a live unit inside the horizon; each other is unscheduled from every calendar entry first, then deleted, and its link dropped; a workout Garmin refuses goes to the end and leaves after 3 refusals, and 3 refusals in a row end the run; on an outage the workout goes to the end and the run stops; the rest follow on the next refreshes without a new confirmation, the card shows "Läuft noch · X von Y", and when none is left a check runs at once, so the card shows "Sauber · N geplant"; a check asked for meanwhile never adds to the confirmed workouts.

Evidence: `backend/sync/garmin_own_cleanup.py:GarminOwnCleanup`, `backend/sync/garmin_strength_push.py:GarminStrengthPushService.own_cleanup`, `backend/http_api/garmin_post.py:GarminOwnWorkoutRoutes`, `public/provider-connections.js:garminOwnWorkoutsView`; `tests/test_garmin_strength_push.py:PastWorkoutRemovalTests` (`test_the_check_sorts_the_apps_surplus_and_counts_intervals_copies`, `test_only_a_fresh_check_is_confirmed_and_exactly_its_ids_go`, `test_a_clean_up_runs_20_per_refresh_and_ends_clean`, `test_a_refused_workout_never_blocks_the_clean_up`, `test_a_failed_final_check_never_shows_the_used_check_again`, `test_a_check_that_could_not_read_everything_is_never_clean`, `test_a_long_library_is_checked_over_several_refreshes`, `test_an_outage_moves_the_workout_behind_the_others`, `test_a_running_clean_up_can_be_stopped_or_replaced_when_stalled`, `test_the_card_routes_check_confirm_and_name_no_workout`), `tests/provider-connections.test.cjs`.
