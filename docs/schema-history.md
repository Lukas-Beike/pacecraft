# Release and database compatibility

The exact current schema, its digest and the acceptance rule are in the
generated [schema reference](schema-reference.md).

Releases preserve the athlete's existing encrypted database. The only
supported baseline is schema version 26, written by release 2.0.5 and frozen
as a test fixture. Startup and restore accept it in place, retaining existing
records and SQLCipher encryption. Older, unknown or newer schemas are rejected
without deleting or partially changing the data: open a version 21 to 25
database or backup with release 2.0.5 first (and an older one with release
1.13.44 before that), then back it up again. Keep the existing `/data` bind
mount and `APP_PASSWORD` when recreating the container, and do not replace or
reset the data directory to resolve a rejected schema. A fresh database is only
required when the athlete explicitly chooses to start over. Future schema
changes add explicit, versioned and transactional migrations from the baseline
with upgrade regression tests; the baseline moves only after the athlete
confirms a newer production schema from the diagnostics report.
The current schema is version 42. This table is the only place that lists
which releases wrote each schema; other documents name a schema by the release
that introduced it ("v29, since 2.1.17"), so a release with an unchanged schema
needs no documentation edit (#3130).

<!-- schema-releases -->
| Schema | Written by releases |
| --- | --- |
| 21 | 1.13.41 to 1.13.44 |
| 22 | 2.0.0 |
| 23 | 2.0.1 |
| 24 | 2.0.2 |
| 25 | 2.0.3 and 2.0.4 |
| 26 | 2.0.5 |
| 27 | 2.1.2 to 2.1.9 |
| 28 | 2.1.10 to 2.1.16 |
| 29 | 2.1.17 to 2.1.19 |
| 30 | 2.1.20 to 2.1.21 |
| 31 | 2.1.22 to 2.1.27 |
| 32 | 2.1.28 to 2.1.50 |
| 33 | 2.1.51 to 2.2.27 |
| 34 | 2.2.28 to 2.2.76 |
| 35 | 2.3.0 to 2.3.5 |
| 36 | 3.0.0 to 3.0.8 |
| 37 | 3.0.9 to 3.0.11 |
| 38 | 3.0.12 |
| 39 | 3.0.13 |
| 40 | 3.0.14 to 3.0.17 |
| 41 | since 3.0.18 |
| 42 | not released yet |

Versions 27 to 41 keep only their shape digests; each enters the chain at its own
upgrade step. Version 10 adds canonical activity detail
(streams, laps and zone times), version 11 the food-database mirror, version 12
stores the Garmin collection as one keyed row per element instead of one large
`garmin_snapshot` value, version 13 adds the maximum speed of each lap, and
version 14 lets Yazio foods into the food-database mirror and saved products,
and version 15 adds canonical sleep periods, zone configurations, provider
statuses, gear with its activity links, the session each activity note was
written for, and the survivor a deleted merged session keeps, version 16
names the start and planned duration of local planning records (planned units,
workout-library entries, competitions, staged Coach plans and adaptive previews)
`starts_at_local` and `planned_duration_s` instead of the Intervals.icu fields
`start_date_local` and `moving_time`, and version 17 stores the Intervals.icu
cycling power curve (best power per duration with its day and activity, plus the
status and window of the latest fetch) as canonical rows, and version 22 stores
executed strength sets (each set's type, exercise category and code,
repetitions, weight, duration and planned workout step) as a detail kind, and
version 23 adds the athlete's own marking of what a session was
(`activity_feedback.purpose`), version 24 records what measured the heart
rate and power of a stream set (chest strap or optical, power meter, trainer
or estimate) and the external sensors its recording named (without serial
numbers), and version 25 stores the first threshold estimate (DFA-a1) of a
chest-strap stream set as a derived result only, never the RR intervals, and version 26 adds
an index that serves the backfill-continuation lookup of sync jobs, and version 27 gives
products one canonical table: own products and foods saved from a database
lookup are rows of `nutrition_products` with an origin (`own` or the
database), the database's fetch time and its further fields; the upgrade moves
every `food_database_entries` row into it and fills only the empty fields of
an own product that holds a food's EAN or id. Version 28 adds
`external_calendar_decisions`, the athlete's training impact per external
calendar event (UID and occurrence start, or the whole UID) apart from the
feed rows the sync replaces; the upgrade only creates the empty table.
Version 29 adds `competitions.location`, the free-text place of a competition
for its race-day weather; the upgrade gives every stored competition an empty
location.
Version 30 adds `session_curves`, each session's computed best-effort curves
with the fingerprint of the inputs they came from, so a restart loads them
instead of recomputing; a row counts only while its fingerprint matches, the
all-time build writes and prunes it, the local data purge deletes it and the
privacy export leaves it out. The upgrade only creates the empty table.
Version 31 adds what the watch recorded beside the streams (#2220): on each lap
the workout step it belonged to, why it ended, its breathing rate (average and
maximum) and Garmin's grade-adjusted speed; on a laps set the executed workout
steps and on a streams set the zone basis of the watch, each a JSON text of
numbers and vocabulary names that its set kind alone may hold. The upgrade adds
only empty columns and changes no row; the columns stay empty until a later
release maps the values. The privacy export gains the same columns (export
format 21).
Version 32 adds diary entries that belong to a session (#3234): the meal types
gain `pre_session` ("Vor der Einheit") and `during_session` ("Während der
Einheit"), an entry gains its drink volume `volume_ml` (NULL means not
stated, never 0) and, in a session slot only, the `session_id` of the local
session it belongs to, read through session merges so a merge, split or
deletion never rewrites it. SQLite cannot change a CHECK, so the upgrade
rebuilds `nutrition_logs`: every row is copied with its values and the new
columns stay empty. The privacy export gains the two columns (export format
22).
Version 33 adds an own product's usual portion and its package size (#3452):
`portion_amount`/`portion_unit` and `package_amount`/`package_unit`, each an
amount above 0 in `g` or `ml` with its unit, or both NULL (not stated). The
upgrade adds only empty columns and changes no row. The privacy export gains
the four columns (export format 23).
Version 34 adds the athlete's own feel after a session (#4199):
`activity_feedback.feel`, Garmin's five-step scale from 1 (very strong) to 5
(very weak), or NULL (not stated). The upgrade adds only an empty column and
changes no row. The privacy export gains the column (export format 24).
Version 35 stores no conversations of the retired in-app Coach any more
(#4404, named exception, athlete 2026-11-30: no export). Its upgrade drops `messages` (with their
attachments, a JSON column) and `coach_action_proposals` (the chat cards),
deletes the Coach's provider state, model selection and usage keys by their
exact names, the OpenAI and Anthropic fields of `provider_credentials` and the
captured OpenAI and Anthropic requests of `diagnostic_capture_entries`. An
in-app `coach_commands` receipt keeps only its status, its change summary and,
per step, the tool, changes, record ids, snapshot and the result's `ok` and
`status`, which the turn undo reads; every row stays. A conversation id that
does not start with `mcp:` becomes NULL in `coach_commands` and
`coach_plan_artifacts`. MCP turns and their undo snapshots (`mcp_snapshot:*`)
stay byte-identical. A restored older backup takes the same step. The
pre-migration copy and the newest restore copy keep the conversations until a
newer copy replaces them. The privacy export drops `messages.jsonl` and
`coach_action_proposals.jsonl` (export format 25).
Version 36 stores no training any more (#4866, named exception, athlete
2026-12-09: Pacecraft keeps nutrition, body values and the energy balance;
training lives in Intervals.icu). Its upgrade drops the training tables with
their rows: the workout library, planned units, planning state, training plans,
adaptive previews, competitions with their sync tombstones, the public event
sources and candidates, the external calendar events and decisions, check-ins,
activity feedback, the canonical sessions and activity records with their
detail sets, streams, laps, zone times, strength sets, analysis and curves,
zone configurations, the power curve, gear with its activity links, sleep
periods and categorical observations (with the sleep and recovery data below:
athlete, 2026-12-10), and the Coach plan drafts
(`coach_plan_artifacts`). `coach_commands` is rebuilt without its reference to
the plan drafts; every receipt keeps every value. The upgrade deletes the raw
provider records other than Garmin's weigh-in and daily summary records, the
remote links of the retired writes (library, planned units, competitions,
metric export, diary meals, check-in illness and bedtime; the body composition
links of Garmin and Wahoo stay), the observations of every metric no kept
feature reads (thresholds, load, fitness, VO2max, race predictions and
records, endurance score, readiness, session metrics and session weather,
sleep, heart rate variability, resting and maximum heart rate, night
oxygen saturation, respiration, Body Battery, hand-logged stress, ratings and
height; body, energy, steps, stress, hydration, intensity-minute and daytime
oxygen values stay), the key/value state of the retired features by exact name
or exact prefix (including the Garmin capability pauses of the retired
sources), the retired bookkeeping inside the stored Garmin state, and the
training fields of the stored profile
(sports, background, volume, availability, constraints, equipment, training
preferences and model, performance notes, weather location, fuelling
tolerance, planned bedtime, the first threshold and the threshold, HRV,
resting heart rate and sleep source preferences). Diary entries lose their
session link (`session_id` becomes NULL) and keep every other value. The
upgrade adds `garmin_activities`, the empty thin feed of Garmin activity
summaries the energy model reads. The pre-migration copy keeps the dropped
data until a newer copy replaces it. The privacy export drops the files of the
dropped tables, `planning.json` and `weather_cache.json` and adds
`garmin_activities.jsonl` (export format 26).
Version 37 adds `race_fuelling_plans`, one race fuelling plan per race day that
an MCP client writes (#4913); the upgrade creates the empty table and changes no
stored row. The privacy export adds `race_fuelling_plans.jsonl` (export format
27), and the local data purge deletes the plans with the diary.
Version 38 adds `session_tolerance`, the gut tolerance the athlete or an MCP
client marks per fuelled session, keyed by its Garmin activity id (#4925); the
upgrade creates the empty table and changes no stored row. The privacy export
adds `session_tolerance.jsonl` (export format 28), and the local data purge
deletes the marks with the diary.
Version 39 adds `diary_day_marks`, the athlete's own mark of a diary day
(`complete` or `exclude`) that replaces the energy model's completeness rule for
that day, set in the app or by an MCP client (#4922); the upgrade creates the
empty table and changes no stored row. The privacy export adds
`diary_day_marks.jsonl` (export format 29), and the local data purge deletes the
marks with the diary.
Version 40 adds the column `planned` to `nutrition_logs` (0 or 1, default 0), the
draft meal of a meal plan that counts nowhere until the athlete takes it over
(#4932); the upgrade adds the column and a partial index and every stored meal
keeps every value as eaten. The privacy export carries the column in
`nutrition_logs.jsonl` (export format 30), and draft meals of past days expire
(athlete decision), each delete kept in the change history.
Version 41 adds `pot_cooks`, one row per saved pot (a saved meal with a cooked
weight) with the local day it was cooked and the weighed cooked weight of that
cook, set in the app or by an MCP client (#5000), and the nullable column
`template_id` to `nutrition_logs`, the pot a new entry was logged from; the
upgrade creates the empty table and adds the column, and every stored entry
keeps every value with its link empty (older entries are matched to a pot by the
saved meal's name). The privacy export adds `pot_cooks.jsonl` and the column in
`nutrition_logs.jsonl` (export format 31), and the local data purge deletes the
cooks with the diary.
Version 42 adds the nullable column `saturated_fat_g` to `nutrition_products`,
a product's saturated fat per basis from its label or food database (#5045),
checked as a number of at least 0; the upgrade adds the column, and every stored
product keeps every value with its saturated fat unknown (NULL, never 0) until
it is entered or refreshed. The privacy export adds the column to
`nutrition_products.jsonl` (export format 32).
Release
2.0.5 upgrades a version 21 to 25 database or backup to it in place within one
transaction, and a failed upgrade leaves it unchanged. Change-history entries
written before version 16 still name the former fields and can no longer be
undone.
Version 18 records the session-RPE rating time. Version 19 names local planned
load and intensity `planned_load` and `planned_intensity` and the frozen target
FTP basis `ftp`; the Intervals.icu adapter retains its provider wire names.
Version 20 adds the favorite flag of saved products. Version 21 gives canonical
observations a lifecycle: a value that Garmin or Wahoo clears or deletes is
retired after the next sync or reprojection of its source record, and it stays
stored but is no longer served. A dateless snapshot record such as the athlete
profile only retires values of its fetch day; values of earlier days stay as
history.

Schema version 9 stores sports in the canonical vocabulary (`sport` such as `ride`, `run` or `strength`, plus `environment` and, for text without a canonical sport, a lossless `sport_detail`) for equipment, competitions, the workout library and planned units. The HTTP API and coach tools keep accepting the previous Intervals.icu-style tokens (for example `VirtualRide` becomes `ride` + `virtual`), and Intervals.icu payloads are unchanged because only the Intervals.icu adapter maps canonical values back to its activity types. Likewise only that adapter maps `starts_at_local` and `planned_duration_s` to the Intervals.icu event and workout fields, and Coach tools take `starts_at_local` and `planned_duration_s` as well.

## One-time upgrade stages

A one-time stage runs once after the release that introduced it and records
that it ran. A stage that carries a version runs again after a version bump, so
the release that counts is the one that introduced its current version. It is
retired (code, registration, diagnostic block and this row) when the baseline
release above is newer than that release: every database the code still opens
(the baseline or later) was written by a release that had it, so it had its
chance to run. Until then it stays, because a database of a kept release must
still get it. An older backup is opened with the baseline release first, which
runs the stages; wait there until the diagnostics show them complete before
upgrading further. Each stage
registered in `extra_followups` of `server.py` has one row; a stage due for
retirement stays listed as `due` until its code is removed (#4603). The session
focus backfill and the profile weekly plan removal (both before 2.0.5) were
retired this way (#4639); their state keys stay in an existing database as
unused rows. The rating backfill removal, the session rebundle, the Garmin
threshold store, the first threshold seed and the cap origin backfill went
with the training features (#4866); schema v36 deletes their state keys.

<!-- one-time-stages -->
| Stage | Introduced | Status |
| --- | --- | --- |
