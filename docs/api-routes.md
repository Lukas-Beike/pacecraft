# HTTP API Routes

This is the HTTP contract of every route registered by `backend/http_api` in
the current build. All routes use the same origin. `Session` means an
authenticated session cookie; `Session + CSRF` means that session plus the
`X-CSRF-Token` header. The request handler checks the access level before any
route code runs; a path that is not in the table answers 404 (an unknown POST
or PUT only after the session and CSRF checks).

The maintenance gate column says where the request handler enters the
maintenance operation gate, which answers 503 `maintenance` during a restore:
`before access` (every PUT, before authentication), `after access` (a POST,
after the session and CSRF checks; the session is checked again inside the
gate) or `no`. Login, logout, chat cancellation and the restore itself are
POST routes outside it; logout enters it only to end the session. GET routes
do not enter it, except the Wahoo callback inside its handler while it
completes the authorization.

The route contracts list only route-specific errors. Every route can also
answer the common errors: 401 without a valid session, 403 without a valid
CSRF token, 429 when rate limited, 503 during maintenance or while the
database is busy, 400, 413 or 415 for a malformed, oversized or non-JSON
request body, 502 or another classified status when a provider request
fails, and 500 for an unexpected failure. Errors are JSON with a German
`error` message and no secret or raw provider text.

Everything between the markers is generated from the route table
(`backend/http_api/route_table.py`): the purpose and the contract are each
handler's docstring. Regenerate it with
`python tests/test_api_routes_doc.py --write`.

<!-- BEGIN GENERATED ROUTES -->
| Method | Path | Access | Maintenance gate | Purpose |
| --- | --- | --- | --- | --- |
| GET | `/api/activities` | Session | no | Activity list page; items carry the local session `id` and `record_ids`. |
| GET | `/api/activities/{id}` | Session | no | The `activity_detail.v1` document of one session (local or provider id). |
| POST | `/api/activities/{id}/feedback` | Session + CSRF | after access | Save, edit or clear the athlete's feedback of one activity. |
| POST | `/api/activities/{id}/session` | Session + CSRF | after access | Confirm, split, merge or delete one session bundle, with a change receipt. |
| GET | `/api/analysis/block-review` | Session | no | Analyse › Belastung › Rückblick: the block review `get_training_report` serves. |
| GET | `/api/analysis/power-profiles` | Session | no | Analysis projection: power profiles or training records. |
| POST | `/api/analysis/refresh` | Session + CSRF | after access | Run a targeted refresh of one analysis area. |
| GET | `/api/analysis/running-dynamics` | Session | no | Running dynamics against the athlete's own runs at the same pace (#2829). |
| GET | `/api/analysis/strength` | Session | no | Analyse › Kraft: how often per week the upper body and the legs were trained. |
| GET | `/api/analysis/training-records` | Session | no | Analysis projection: power profiles or training records. |
| GET | `/api/analysis/trend-history` | Session | no | The history of a longer trend period: 3, 6 or 12 months. |
| GET | `/api/analysis/trends` | Session | no | Pace at equal heart rate and recurring sessions, as the Coach reads them (#2802). |
| GET | `/api/analysis/week-review` | Session | no | The local review of one ISO week against the week before (#2805). |
| GET | `/api/auth/status` | Public | no | Current login status. |
| GET | `/api/body/body-fat` | Session | no | The body fats the athlete entered as a percentage, newest first. |
| PUT | `/api/body/body-fat` | Session + CSRF | before access | Save one body fat percentage; one of the same day is replaced. |
| PUT | `/api/body/body-fat/remove` | Session + CSRF | before access | Remove the entered body fat of one day. |
| GET | `/api/body/energy` | Session | no | Resting and daily expenditure per source for one diary day. |
| GET | `/api/body/skinfolds` | Session | no | The athlete's 3-site skinfold measurements, newest first. |
| PUT | `/api/body/skinfolds` | Session + CSRF | before access | Save one 3-site skinfold measurement; one of the same day is replaced. |
| PUT | `/api/body/skinfolds/remove` | Session + CSRF | before access | Remove the skinfold measurement of one day. |
| GET | `/api/body/weight` | Session | no | The weights the athlete entered by hand, newest first. |
| PUT | `/api/body/weight` | Session + CSRF | before access | Save one weight the athlete entered; one of the same day is replaced. |
| PUT | `/api/body/weight/remove` | Session + CSRF | before access | Remove the entered weight of one day. |
| GET | `/api/bootstrap` | Session | no | Initial authenticated client state. |
| GET | `/api/briefing` | Session | no | What needs the athlete's attention now, the list the calendar shows as "Offen" (#4585). A read; nothing is written or sent, no model runs. |
| GET | `/api/change-history` | Session | no | One newest-first page of the local change history. |
| POST | `/api/change-history/undo` | Session + CSRF | after access | Apply an undo from the change history. |
| POST | `/api/change-history/undo-batch` | Session + CSRF | after access | Undo the changes of one write together, as a period replacement returns them. |
| POST | `/api/change-history/undo-turn` | Session + CSRF | after access | Undo every tracked write of one Coach turn. |
| POST | `/api/chat/cancel` | Session + CSRF | no | Cancel running Coach work of this session. |
| GET | `/api/chat/history` | Session | no | Coach conversation history page, optionally searched. |
| GET | `/api/chat/receipt` | Session | no | Receipt of one Coach turn. |
| POST | `/api/chat/reset` | Session + CSRF | after access | Reset the Coach conversation. |
| GET | `/api/chat/status` | Session | no | Status of this session's Coach work. |
| POST | `/api/chat/stream` | Session + CSRF | after access | Stream one Coach turn as server-sent events. |
| GET | `/api/checkins` | Session | no | The stored check-in of one day, for the check-in form. |
| POST | `/api/checkins` | Session + CSRF | after access | Enter or correct the daily check-in of one day. |
| POST | `/api/coach/actions/cancel` | Session + CSRF | after access | Cancel a Coach proposal. |
| POST | `/api/coach/actions/confirm` | Session + CSRF | after access | Confirm a Coach proposal. |
| POST | `/api/coach/actions/execute` | Session + CSRF | after access | Execute a confirmed Coach proposal. |
| PUT | `/api/competitions` | Session + CSRF | before access | Create or update one local competition the athlete entered. |
| PUT | `/api/competitions/remove` | Session + CSRF | before access | Delete one local competition. |
| GET | `/api/competitions/{id}/race-plan` | Session | no | Race plan of one stored competition, computed from local data. |
| POST | `/api/competitions/{id}/resolve` | Session + CSRF | after access | Keep the local competition or take the Intervals.icu one; nothing is sent. |
| GET | `/api/context-preview` | Session | no | Preview of the context the Coach receives. |
| GET | `/api/diagnostics` | Session | no | Diagnostic report. |
| POST | `/api/diagnostics/delete` | Session + CSRF | after access | Clear the stored diagnostics. |
| POST | `/api/equipment` | Session + CSRF | after access | Create, edit or retire one piece of equipment, stored locally (#2879). |
| POST | `/api/equipment/assignment` | Session + CSRF | after access | Assign one session or planned unit its equipment, or none, stored locally. |
| POST | `/api/equipment/maintenance` | Session + CSRF | after access | Record one maintenance entry for a piece of equipment, stored locally. |
| GET | `/api/equipment/planned` | Session | no | The equipment choice of one planned unit, as its calendar card shows it (#3011). |
| POST | `/api/equipment/rules` | Session + CSRF | after access | Set one kind of session's default equipment from today on, stored locally (#3014). |
| POST | `/api/equipment/rules/apply` | Session + CSRF | after access | Give a rule's item to the earlier sessions of its kind without an own choice. |
| GET | `/api/equipment/rules/preview` | Session | no | Count the earlier sessions a rule apply would give its item (#3014). |
| POST | `/api/external-calendar/decisions` | Session + CSRF | after access | Set or remove how one calendar event affects training; nothing remote. |
| POST | `/api/external-calendar/sync` | Session + CSRF | after access | Queue a provider synchronization, or a targeted refresh of the external calendars or the weather. |
| GET | `/api/feedback` | Session | no | Activity feedback projection. |
| POST | `/api/garmin/disconnect` | Session + CSRF | after access | Connect Garmin with credentials or an MFA code, or disconnect it. |
| GET | `/api/garmin/full-resync` | Session | no | State and outcome of the full resync started in the background. |
| POST | `/api/garmin/full-resync` | Session + CSRF | after access | Start the confirmed full resync in the background (`202` with `operation_id`; `200` `already_running` while one runs). |
| POST | `/api/garmin/login` | Session + CSRF | after access | Connect Garmin with credentials or an MFA code, or disconnect it. |
| POST | `/api/garmin/login/mfa` | Session + CSRF | after access | Connect Garmin with credentials or an MFA code, or disconnect it. |
| GET | `/api/garmin/own-workouts` | Session | no | The state of the app's own Garmin workouts for the Garmin card. |
| POST | `/api/garmin/own-workouts/cancel` | Session + CSRF | after access | Stop a running clean-up of the app's own Garmin workouts. |
| POST | `/api/garmin/own-workouts/check` | Session + CSRF | after access | Ask for a check of the app's own Garmin workouts. |
| POST | `/api/garmin/own-workouts/cleanup` | Session + CSRF | after access | Remove exactly the surplus workouts one check found. |
| POST | `/api/garmin/sync` | Session + CSRF | after access | Queue a provider synchronization, or a targeted refresh of the external calendars or the weather. |
| GET | `/api/health` | Public | no | Liveness and maintenance state. |
| POST | `/api/infection-hint/ill` | Session + CSRF | after access | Answer today's infection hint with "Ich bin krank" (#3821). |
| POST | `/api/infection-hint/well` | Session + CSRF | after access | Answer today's infection hint with "Mir geht's gut" (#3821). |
| POST | `/api/intervals/competitions/send` | Session + CSRF | after access | Queue the Intervals.icu competition sync the athlete pressed, deletions included. |
| GET | `/api/library` | Session | no | Workout library page. |
| POST | `/api/library` | Session + CSRF | after access | Save a new local library entry, the Coach's template `create`, without a remote write. |
| POST | `/api/library/{id}/archive` | Session + CSRF | after access | Take a library entry out of the library after the athlete confirmed it. |
| GET | `/api/library/{id}/blocked-days` | Session | no | Name the days a library entry could not be planned on. A read; nothing is written. |
| POST | `/api/library/{id}/delete` | Session + CSRF | after access | Delete a never-synced library entry for good after the athlete confirmed it. |
| POST | `/api/library/{id}/restore` | Session + CSRF | after access | Bring an archived library entry back into the library. |
| POST | `/api/library/{id}/schedule` | Session + CSRF | after access | Plan a library entry on one day as a local unit, without a remote write. |
| POST | `/api/library/{id}/update` | Session + CSRF | after access | Change a library entry's content, the Coach's template `update`. |
| POST | `/api/login` | Public | no | Create a session. |
| POST | `/api/logout` | Session + CSRF | no | End the current session. |
| GET | `/api/logs` | Session | no | Recent redacted log entries. |
| POST | `/api/logs/delete` | Session + CSRF | after access | Clear the server log. |
| GET | `/api/logs/download` | Session | no | Download the redacted server log as JSON lines. |
| POST | `/api/metric-export/automatic` | Session + CSRF | after access | Intervals.icu write: switch the automatic metric export (consent per field). |
| GET | `/api/nutrition/day` | Session | no | Nutrition day summary with macro ranges. |
| POST | `/api/nutrition/entry` | Session + CSRF | after access | Log a meal; returns a `change` undo reference. |
| POST | `/api/nutrition/entry/add-product` | Session + CSRF | after access | Add a saved product to a logged meal as one more component. |
| GET | `/api/nutrition/entry/components` | Session | no | The components of a logged meal, as the edit addresses them (#3948). |
| POST | `/api/nutrition/entry/components` | Session + CSRF | after access | Remove, resize, swap or add components of a logged meal, and change its day, type or time (#3948, #3985, #4270). |
| POST | `/api/nutrition/entry/delete` | Session + CSRF | after access | Delete a logged meal. |
| POST | `/api/nutrition/entry/estimate` | Session + CSRF | after access | Mark a meal's amounts as estimated (restaurant, friends), or clear the mark. |
| POST | `/api/nutrition/entry/session` | Session + CSRF | after access | Attach a "Vor/Während der Einheit" entry to the session the athlete chose. |
| GET | `/api/nutrition/products` | Session | no | Product search, barcode lookup or food database entries. |
| POST | `/api/nutrition/products` | Session + CSRF | after access | Save a confirmed product. |
| PUT | `/api/nutrition/products` | Session + CSRF | before access | Update a confirmed saved product. |
| POST | `/api/nutrition/products/archive` | Session + CSRF | after access | Archive a product. |
| GET | `/api/nutrition/products/cleanup` | Session | no | The products a cleanup with `days` would remove (#3444). |
| POST | `/api/nutrition/products/cleanup` | Session + CSRF | after access | Remove the products not used for `days`, as one undoable run (#3444). |
| POST | `/api/nutrition/products/database/delete` | Session + CSRF | after access | Forget a food database entry. |
| POST | `/api/nutrition/products/database/refresh` | Session + CSRF | after access | Re-check one food database entry or own product online now; gaps fill. |
| POST | `/api/nutrition/products/extract` | Session + CSRF | after access | Extract a product from a label photo; the image is not stored. |
| POST | `/api/nutrition/products/favorite` | Session + CSRF | after access | Mark or unmark a product as favorite. |
| POST | `/api/nutrition/products/lookup` | Session + CSRF | after access | Look a product up by barcode or name, local products first. |
| GET | `/api/nutrition/products/refresh-all` | Session | no | The progress of the current or last run re-checking every product. |
| POST | `/api/nutrition/products/refresh-all` | Session + CSRF | after access | Re-check every product in the background; gaps fill, known values stay. |
| POST | `/api/nutrition/refresh` | Session + CSRF | after access | Run a targeted nutrition refresh. |
| GET | `/api/nutrition/session-fuelling` | Session | no | Drinking and carbohydrates for a long planned run or ride (#2804). |
| GET | `/api/nutrition/templates` | Session | no | The saved meals, each for one portion. |
| POST | `/api/nutrition/templates` | Session + CSRF | after access | Create or change a saved meal, with the server's nutrient values. |
| POST | `/api/nutrition/templates/delete` | Session + CSRF | after access | Delete a saved meal; logged diary entries stay as they are. |
| POST | `/api/nutrition/templates/from-entry` | Session + CSRF | after access | Keep a logged meal as a saved meal. |
| POST | `/api/nutrition/templates/log` | Session + CSRF | after access | Log a saved meal on a day, for a number of portions. |
| GET | `/api/nutrition/week` | Session | no | Nutrition week summary of the closed days before today. |
| POST | `/api/nutrition/yazio/check` | Session + CSRF | after access | Explicitly check Yazio authentication; the result is kept in memory. |
| GET | `/api/nutrition/yazio/status` | Session | no | Last local Yazio authentication check, without contacting Yazio. |
| GET | `/api/performance` | Session | no | Performance projection. |
| GET | `/api/plan` | Session | no | Planning projection. |
| GET | `/api/plan/checks` | Session | no | The plan checks' findings on the planned units now. A read; nothing is written. |
| GET | `/api/planned-units/{id}/blocked-days` | Session | no | Name the days a move of one planned unit would be refused. A read; nothing is written. |
| POST | `/api/planned-units/{id}/date` | Session + CSRF | after access | Move a planned unit to another day without a remote write. |
| POST | `/api/planned-units/{id}/delete` | Session + CSRF | after access | Delete a planned unit from the calendar without a remote write (#3027). |
| POST | `/api/planned-units/{id}/focus` | Session + CSRF | after access | Set or clear the focus of a planned unit without a remote write. |
| POST | `/api/planned-units/{id}/garmin-exercise` | Session + CSRF | after access | Assign the Garmin catalogue exercise of one strength exercise of a unit. |
| POST | `/api/planned-units/{id}/update` | Session + CSRF | after access | Change a unit's content or day without a remote write. |
| POST | `/api/planning/replan/apply` | Session + CSRF | after access | Apply the shown preview to future local units; remote only with `sync_illness_to_intervals`. |
| POST | `/api/planning/replan/preview` | Session + CSRF | after access | Compute and store a fresh replan preview (#4404 G10); no unit changes until it is applied. |
| GET | `/api/privacy/backup` | Session | no | Download the encrypted database backup. |
| POST | `/api/privacy/delete` | Session + CSRF | after access | Delete the local athlete data after the typed confirmation (`confirm`). |
| GET | `/api/privacy/delete/preview` | Session | no | Preview of the local data deletion. |
| GET | `/api/privacy/export` | Session | no | Download the privacy export archive. |
| GET | `/api/privacy/gps` | Session | no | GPS-track setting and stored-track count. |
| POST | `/api/privacy/gps` | Session + CSRF | after access | Turn GPS-track storage on or off (`enabled`). |
| POST | `/api/privacy/gps/delete` | Session + CSRF | after access | Delete every stored GPS track and the routes derived from them after the typed confirmation (`confirm`). |
| POST | `/api/privacy/restore` | Session + CSRF | no | Restore a database backup; ends every session. |
| GET | `/api/profile` | Session | no | Profile, competitions and the threshold estimates. |
| PUT | `/api/profile` | Session + CSRF | before access | Patch only the submitted profile fields. |
| POST | `/api/profile/first-threshold/adopt` | Session + CSRF | after access | Adopt the shown first threshold estimate into the profile. |
| GET | `/api/providers/connections` | Session | no | Last local connection check per provider, without contacting any provider. |
| POST | `/api/providers/{provider}/check` | Session + CSRF | after access | Explicitly run one bounded read-only connection check for an OpenAI, Claude, Intervals.icu, Garmin, Wahoo or Open-Meteo provider and record an in-memory result. |
| GET | `/api/push` | Session | no | Read the push switches and whether this device is subscribed. |
| POST | `/api/push/key` | Session + CSRF | after access | Return the public VAPID key a browser subscribes with. |
| POST | `/api/push/preferences` | Session + CSRF | after access | Switch notification types on or off. |
| POST | `/api/push/subscribe` | Session + CSRF | after access | Store this device's push subscription. |
| POST | `/api/push/unsubscribe` | Session + CSRF | after access | Remove this device's push subscription. |
| GET | `/api/readiness` | Public | no | Readiness status; 503 while not ready. |
| POST | `/api/routes/rename` | Session + CSRF | after access | Rename one recognised activity route; nothing is written remotely. |
| PUT | `/api/settings/automatic-turns` | Session + CSRF | before access | Switch the automatic Coach turns on or off. |
| PUT | `/api/settings/credentials` | Session + CSRF | before access | Save or clear provider credentials in the encrypted database. |
| GET | `/api/settings/mcp` | Session | no | List the MCP credentials and whether MCP is enabled. |
| POST | `/api/settings/mcp` | Session + CSRF | after access | Create an MCP credential and show its token once. |
| POST | `/api/settings/mcp/{id}/revoke` | Session + CSRF | after access | Revoke an MCP credential; its next request is refused, and the sync and refresh jobs its calls queued that have not started are cancelled. |
| PUT | `/api/settings/model` | Session + CSRF | before access | Select the Coach model of one task. |
| PUT | `/api/settings/service-tier` | Session + CSRF | before access | Select the OpenAI service tier. |
| PUT | `/api/settings/thinking-level` | Session + CSRF | before access | Select the thinking level. |
| GET | `/api/state/events` | Session | no | Authenticated state event stream. |
| POST | `/api/sync/jobs` | Session + CSRF | after access | Queue a sync job. |
| GET | `/api/sync/jobs/{id}` | Session | no | Result of one sync job. |
| GET | `/api/sync/status` | Session | no | Synchronization status. |
| GET | `/api/thresholds/estimates` | Session | no | The LT1 and LT2 estimates of each sport over one window. |
| POST | `/api/thresholds/zones` | Session + CSRF | after access | Take the previewed heart-rate zones of a threshold change over (#4524). |
| POST | `/api/training-plans` | Session + CSRF | after access | Save a new local plan without units. |
| GET | `/api/training-plans/drafts` | Session | no | The open plan drafts, whoever staged them (the Coach or an MCP client). A read for the shown checks. |
| POST | `/api/training-plans/drafts/{id}/approve` | Session + CSRF | after access | Save a staged plan draft as the athlete's plan; the tool's commit under the same plan checks. |
| POST | `/api/training-plans/drafts/{id}/discard` | Session + CSRF | after access | Close a staged plan draft without saving a plan. |
| POST | `/api/training-plans/{id}/delete` | Session + CSRF | after access | Delete a plan after the athlete confirmed it; its units stay without the plan. |
| POST | `/api/training-plans/{id}/replace` | Session + CSRF | after access | Swap the plan's units of a period for new ones, as the Coach's plan replacement (#4024). |
| POST | `/api/training-plans/{id}/update` | Session + CSRF | after access | Change a plan's name, goal, dates or status; its units stay as they are. |
| GET | `/api/wahoo/callback` | Public | no | Wahoo OAuth redirect target; answers 302 to the app. |
| POST | `/api/wahoo/connect` | Session + CSRF | after access | Start the Wahoo OAuth connection or disconnect Wahoo. |
| POST | `/api/wahoo/disconnect` | Session + CSRF | after access | Start the Wahoo OAuth connection or disconnect Wahoo. |
| GET | `/api/wahoo/full-resync` | Session | no | State and outcome of the full resync started in the background. |
| POST | `/api/wahoo/full-resync` | Session + CSRF | after access | Start the confirmed full resync in the background (`202` with `operation_id`; `200` `already_running` while one runs). |
| POST | `/api/wahoo/sync` | Session + CSRF | after access | Queue a provider synchronization, or a targeted refresh of the external calendars or the weather. |
| GET | `/api/weather` | Session | no | Weather projection. |
| POST | `/api/weather/sync` | Session + CSRF | after access | Queue a provider synchronization, or a targeted refresh of the external calendars or the weather. |
| GET | `/api/zones` | Session | no | Local and provider zone configurations. |
| PUT | `/api/zones` | Session + CSRF | before access | Save one local zone configuration. |
| POST | `/api/zones/lt2/adopt` | Session + CSRF | after access | Adopt one value of a local LT2 estimate as the threshold in effect. |
| PUT | `/api/zones/remove` | Session + CSRF | before access | Remove one local zone configuration. |
| POST | `/api/zones/threshold-offers/dismiss` | Session + CSRF | after access | Dismiss one open LT1 or LT2 offer for its exact value (#4135). |
| GET | `/mcp` | MCP bearer | no | Refuse the MCP event stream; this server answers in JSON only. |
| POST | `/mcp` | MCP bearer | inside, after the network check | Answer one MCP JSON-RPC request from an allowed client. |

## Route contracts

### `GET /api/activities`

Request: query `cursor` (opaque `next_cursor` of the previous page,
base64url JSON `{"v": 3, "after": [started_at, id], "day": "YYYY-MM-DD"}`;
any other version or an unrecognized cursor returns the first page),
`limit` (1 to 250, default 100; unparsable gives 100) and `days` (-1 for
all, else clamped to 1 to 3650; default and unparsable value -1).

Response: 200 with `snapshot_synced_at`, `activities` (newest session
first; per item the local session `id`, `record_ids` mapping each provider
to its activity id, and the attached feedback), `next_cursor` (null on the
last page), `limit` and `days`.

Errors: none beyond the common ones.

### `GET /api/activities/{id}`

Request: path `id`, URL-decoded: the local session id (`act_...`) or the
provider activity id of one of the session's records, as long as it
names one session; query `include=session_report` (the session
details ask for it) adds the report; no body.

Response: 200 with `ok`, the document (`contract`, `session`, `metrics`,
`streams`, `laps`, `workout_steps`, `device_zones`, `zones`,
`strength_sets`, `analysis`, `detail_data` and more, plus `weather` and `route` when stored, and `data_scope`),
`planned_adherence` for a run or ride the calendar pairs with a local
planned unit (each step's time in target, the score and zone times),
`step_test` for a run paired with a step-test unit (#3833: `lt1` and
`lt2`, each `status` `ok` with `heart_rate_bpm`, `pace_seconds_per_km`
and `quality`, or `not_reached`/`unknown` with `reason`; `stages`,
`analysable_stages`, `artifact_share_pct`, `source`, `method`; `status` `no_rr`
without a stored DFA-α1 window series),
`session_report` when asked for, for a run or ride the report covers (#4606: the
report `get_activity_details` returns, built by the same code: `checks`
each with `id`, `title`, `value`, `unit`, `rule`, `threshold`, `measure` (the number the threshold judges), `basis`
`personal`, `plan` or `fixed`, `verdict` `ok`, `notable`, `unknown` or
`not_applicable`, `reason` and `severity`; `lead`, `notable`, `unknown`
and `facts`; no streams),
and `session_bundle` (the session's provider copies and merge
candidates; null when the session is not live).

Errors: 400 `invalid_activity_request` "Die Aktivität konnte nicht
eindeutig zugeordnet werden." when the id is empty or longer than 200
characters; 404 `activity_details_not_found` "Diese Aktivität ist lokal
nicht vorhanden." when the id is unknown, ambiguous or has no records.

### `POST /api/activities/{id}/feedback`

Request: path `{id}`, a local session id or the provider activity id of one
of the session's records; the feedback is stored under the live session.
JSON body, every field optional, an omitted field keeps its stored value:
`notes` (string, trimmed, cut to 4000 characters), `session_rpe` (number 0
to 10 or `null`), `deviation_reason` (string, cut to 500 characters),
`purpose` (`training`, `race`, `commute`, `warmup`, `cooldown`, or `null`
or `""` to clear), `feel` (the athlete's feel on Garmin's scale, integer 1
very strong to 5 very weak, or `null`), `activity_name` (cut to 200) and
`activity_date` (cut to 40). Clearing every content field removes the feedback. A repeated
`Idempotency-Key` header (UUID) answers the stored result and writes
nothing; the same key on another path answers 409.

Response: 200 `{"status": "ok", "activity_feedback", "change",
"session_rpe_load"}`. `activity_feedback` is the effective feedback
(`activity_id`, `activity_name`, `activity_date`, `notes`, `session_rpe`,
`deviation_reason`, `created_at`, `updated_at`, `session_rpe_rated_at`,
`purpose`, `feel`; an unset `purpose` or `feel` is left out), `null` after
clearing; `change` is the undo reference;
`session_rpe_load` is left out when its read fails.

Errors: 400 "Der Aktivitäts-RPE muss zwischen 0 und 10 liegen."; 400 "Die
Art der Einheit ist unbekannt." for another `purpose`; 400 "Das Gefühl muss
zwischen 1 und 5 liegen." for another `feel`; 400 "Die Aktivität
konnte nicht eindeutig zugeordnet werden." for an id longer than 200
characters; 409 "Die Aktivität lässt sich keiner Einheit eindeutig
zuordnen; die Art der Einheit kann nicht markiert werden." for a `purpose`
on an id that leads to no single session; 409 "Zu viele Rückmeldungen für
diese Einheit, um sie mit Undo zu ändern." A body with non-empty
`notes`, a non-null `session_rpe` or `feel`, a non-empty
`deviation_reason` or a `purpose` is a save only for a live session: 404 "Die Aktivität ist im
aktuellen lokalen Trainingssnapshot nicht vorhanden." otherwise.

### `POST /api/activities/{id}/session`

Request: path `{id}`, a local session id (`act_...`; a merged alias leads to
its survivor); JSON body `{"action": string}` with `action` one of
`confirm`, `split` (`member_id`: session id of the provider copy to detach),
`merge` (`other_id`: session id of the other session) or `delete`
(`confirmed: true` required). Records and provider data are not changed;
nothing is deleted at a provider.

Response: 200 `{"status", "activity_id", "change", "session_bundle"}`.
`status` is `confirmed`, `split`, `merged` or `deleted`; `change` is the
undo reference; `session_bundle` is the current bundle of `activity_id`
(`activity_id`, `link_kind`, `athlete_confirmed`, `members`,
`merge_candidates`), `null` when that session is no longer live.

Errors: 400 "Unbekannte Korrektur." for a missing or unknown `action`; 409
"Das Löschen muss bestätigt werden." for `delete` without `confirmed:
true`; 404 "Diese Aktivität ist nicht (mehr) vorhanden." when `id` (or
`other_id`) names no live session. Split: 409 "Diese Aufzeichnung gehört
nicht zu der Aktivität." for a `member_id` outside the bundle, 409 "Die
Aktivität besteht nur aus einer Aufzeichnung." for a single copy. Merge:
409 "Beide Angaben bezeichnen dieselbe Aktivität." for one session, 409
"Nur Aktivitäten desselben Tages können zusammengeführt werden.", 409
"Beide Aktivitäten enthalten eine Aufzeichnung derselben Quelle und können
nicht zusammengeführt werden." Any action: 409 "Diese Aktivität ist zu
groß für eine rücknehmbare Korrektur." beyond 16 touched sessions.

### `GET /api/analysis/block-review`

Request: query `window` (optional): `4`, `8` (default), `12` whole weeks up
to today or `test` (since the last completed test unit, else the last 8
weeks); no body.

Response: 200 with the report's `block_review` (`start`, `end`,
`effective_end`, `weeks`, `plan_available`, `compliance`, `volume`, `load`,
`performance`, `last_test`, ...); the same computation as the Coach tool,
stored values only, no provider request.

Errors: 400 "Ungültiger Rückblickzeitraum." for another `window`;
503 "Die Blockauswertung ist nicht verfügbar.".

### `GET /api/analysis/power-profiles`, `GET /api/analysis/training-records`

Request: `power-profiles` takes no query and no body. `training-records`
takes the optional query `record_type` (only `equipment`) and `record_id`
(a UUID, required with `record_type`); no body.

Response: 200. `power-profiles`: `status` (`ok` or `insufficient_data`),
`best`, `critical_power`, `power_meter_changes`, `activities`, `windows`
(keys `28` and `90`), `running`, `method`, `method_version`,
`input_fingerprint`, `scope` and `all_time` (the window of every stored
session, for the analysis cards only; `{"status": "pending"}` before its
first background read finished, `{"status": "failed"}` after a failed one). `training-records`: `{"equipment": object}`
without query, `{"record_type": "equipment", "record": object}` for one
record.

Errors: `training-records` only: 400 "Unbekannte Datensatzart."; 400
"Ungültige Datensatz-ID."; 503 "Einzelne Trainingsdatensätze sind nicht
verfügbar.". `power-profiles`: none beyond the common ones.

### `POST /api/analysis/refresh`

Request: JSON body `{"area": string, "days": integer}`. `area` is required:
`load`, `performance`, `recovery` or `sessions`. `days` is optional, `28` or
`91`, and only for `load` and `recovery` (default 91 for `load`, 28 for
`recovery`); the other areas use fixed windows.

Response: 200 with `area`, `status` (`ok`, `partial`, `already_running` or
`failed`), `refreshed_sources`, `incomplete_sources`, `pending_sources`,
`not_refreshed_sources` (source names) and `source_status` (per source name
its status string). Garmin is read for every area, Wahoo also for
`sessions` and `performance`; a source that is not configured is left out.

Errors: 400 "Ungültiger Analysebereich."; 400 "Ungültiger Analysezeitraum.";
503 `analysis_refresh_unavailable` "Die gezielte Aktualisierung ist nicht
verfügbar.".

### `GET /api/analysis/running-dynamics`

Request: query `activity_id` (the local session id, at most 200
characters); no body.

Response: 200 with `status` (`pending` before the first background read
of every stored session finished, `failed` after a failed one, else
`ok`), and with `ok` `stale` and `session` (the run's rating per pace
band and per value; null without a stored run).

Errors: 400 "Ungültige Aktivitäts-ID." for a missing id or one longer
than 200 characters.

### `GET /api/analysis/strength`

Request: query `weeks` (optional): 4, 13 (default), 26 or 52; no body.

Response: 200 with `start`, `end` (the calendar weeks up to today) and
`weeks` (`week_start`, `sessions`: completed strength sessions, `upper`
and `legs`: sessions that trained that side, a full body session both,
`unknown`: sessions that decide neither, never guessed; 0 without one).
No strength load. `hard_sets` (M15, derived, not measured): per week
`done` and `planned` sets per region (`legs`, `push`, `pull`, `core`,
`other`), `warmup_sets`, `sessions_without_sets`, `unmapped` names, and the category
`mapping`.

Errors: 400 "Ungültiger Analysezeitraum." for another `weeks`.

### `GET /api/analysis/trend-history`

Request: query `days`: `91`, `182` or `365`; no body. Read only when the
athlete picks 6 or 12 months (3 Monate is served by the performance state).

Response: 200 with `start`, `end`, `days`, `history` (shaped like
`performance.history` over the span, with one body window named after it,
for example `182d`; its `load_coverage` names the strength sessions without
a load per window, `28d` and this span), `training_focus` (that many days) and
`personal_recovery` (its baselines' `history` over the same span).
Stored values only; no provider request.

Errors: 400 "Ungültiger Analysezeitraum." for another `days`.

### `GET /api/analysis/trends`

Request: no query, no body.

Response: 200 with `pace_at_heart_rate`, the run trend of the Coach's
12-week progress review (`method`, `unit`, `scope` and `run` per
environment `outdoor` and `indoor`: `status`, `heart_rate_band_bpm`,
`sources`, `sessions` with `date`, `activity_id`, `pace_s_per_km`,
`earlier`, `later` and `change_s_per_km`; or only `status`
`insufficient_data` or `outside_curve_window`; a block without a value
carries `not_covered` with a `code` and a short `label`), and `recurring`, the
Coach's comparisons section with each observation cut to `date`,
`activity_id`, `name`, `source`, `steps` (`target`, `unit`, `mean`,
`status`) and `repeat_groups`, and `control_runs`, the Coach report section
of that name (#4590: `routes` with the marked runs as `points`, no trend).
It changes no state and calls no provider.

Errors: none beyond the common ones.

### `GET /api/analysis/week-review`

Request: optional query `week`: `current` (default), `previous` or the
ISO date of a Monday from this week back to 51 weeks before it, the
weeks the stored check-ins cover (#3298); no body.

Response: 200 with `method`, `week_start`, `week_end`, `effective_end`,
`plan` (`planned`, `completed`, `missed`, `open`, `duration_share`,
`missed_units`), `load` (`this_week`, `week_before`, `shares`),
`recovery` (per metric `mean`, `nights`, `unit`, `source`, `week_before`,
`position`), `notable` and `checkins`. Computed from local summaries;
no model is asked.

Errors: 400 "Ungültige Woche." for another `week`, a day that is no
Monday, a future week or one more than 51 weeks back.

### `GET /api/auth/status`

Request: no body; the session cookie is read if present.

Response: 200 with `authenticated` (boolean) and `maintenance` (`active`,
`running_operations`).

Errors: none beyond the common ones.

### `GET /api/body/body-fat`

Request: no query, no body.

Response: 200 with `entries` (every active one, each `date` and `pct`).

Errors: none beyond the common ones.

### `PUT /api/body/body-fat`

Request: JSON body `{"date": "YYYY-MM-DD", "pct": number}`, 2 to 70 %
(comma decimals allowed). The date must not be in the future. A repeated
`Idempotency-Key` header (UUID) answers the stored result and writes
nothing; the same key on another path answers 409.

Response: 200 as `GET /api/body/body-fat`.

Errors: 400 "Das Datum fehlt oder ist ungültig."; 400 "Das Datum darf
nicht in der Zukunft liegen."; 400 "Der Körperfettanteil braucht einen
Wert in %."; 400 "Der Körperfettanteil muss zwischen 2 und 70 %
liegen.".

### `PUT /api/body/body-fat/remove`

Request: JSON body `{"date": "YYYY-MM-DD", "confirmed": true}`.

Response: 200 as `GET /api/body/body-fat`.

Errors: 400 "Das Löschen eines Körperfettwerts muss bestätigt werden."
unless `confirmed` is `true`; 400 "Das Datum fehlt oder ist ungültig.";
404 "Für diesen Tag gibt es keinen eingetragenen Körperfettwert.".

### `GET /api/body/energy`

Request: optional query `date` (ISO day, tomorrow or earlier; default
yesterday); no body. Today's read carries `tomorrow` (#4591): `day`,
`expected_total_kcal` (as below, for tomorrow's planned units, with the
usual steps and digestion and nothing counted so far), `carbs_g` (the
day's carbohydrate range, `[low, high]`; null without a weight) and
`fuelling` (the advice of `GET /api/nutrition/session-fuelling` with
`sport`, for the first planned run or ride of an hour or more by its
known start; null without one). With tomorrow as `date` only that part
answers, with `day_partial` true, from today's read.

Response: 200 with `end` (yesterday, where the windows end), `day` (the
day the source rows show) and `day_partial` (true for today, whose values
are still partial; today `device` takes the newest full day's resting
kcal of the 7 days before as `resting_kcal`, named by `resting_from`, or
has none with `resting_missing` `no_recent_resting`), `expected_total_kcal`
(today only, else null: the outlined source's total with the latest
window's mean steps and digestion and today's planned units costed from
their planned duration; null while a part is unknown),
`energy_availability` (the 7-day mean of the intake less the sessions'
net exercise energy per kg fat-free mass, `kcal_per_kg_ffm` over `days`
complete days, `below` the floor of 30; null under 5 days or without a
fat-free mass), `loss_rate` (the 28-day weight line's fall in
`pct_per_week` of body mass, `fast` above 1; null when it is not
falling), `windows` (the 12
weekly 4-week window ends,
oldest first), `rows` (`katch_mcardle`, `cunningham`, `device` (the
wearable's estimate) and `own`, each with `resting_kcal`, `total_kcal`
and their nominal 95 % `*_band_kcal`; the first three show `day`: its
resting rate, its everyday and sport (0 without a session) and its
digestion (null without logged meals, then no total; today a part whose
input has not arrived counts 0 so far and is named in `pending_parts`,
an unknown part stays null, #3494); `own` stays on its
latest 28-day window, named by `window_days`; the first three also with
`errors_kcal` per window and `mean_error_kcal` over the shared windows
(`window_basis` lists each window oldest first: `end`, `days`,
`complete_days`, `flagged_days`, `weighins`, `adaptive_tdee_kcal` with
its band or `insufficient`, `stable`, the stores' `deficit_kcal` with
its band, and per source `total_kcal` and the signed `error_kcal`,
whose absolute values `errors_kcal` holds, #4558), and `split` (`resting_kcal`, `neat_kcal`, `sport_kcal`, `tef_kcal`, and
`shared` with `neat`, `sport`, `tef` true for each part every row
computes alike; null until
known); null without a basis; `own` also has `resting_implausible`, true
when its residual band lies entirely below the resting reference band,
with its resting value and band then null; where its residual exceeds
the resting reference, its `resting_kcal` and band are the reference's
and `split` adds `resting_source` (`katch_mcardle` or `device`),
`unmeasured_kcal` and `unmeasured_band_kcal`, #3550), `best` (the source whose lead over the next
exceeds the adaptive TDEE's mean band over at least 4 shared windows,
else null), `outlined` (`best`, else the source with the lowest
`mean_error_kcal`: the one source the diary outlines, `goal` prices and
Verlauf names for every period, #3613), `fit` (`shared_windows`, `windows`, `min_windows`,
`reference_band_kcal`), `fit_scale` (Verlauf's periods `28d`, `91d`,
`182d` and `365d`, #3704: `days`, `own_days`, `span_start`, `span_end`, `own_kcal`,
`own_band_kcal`, `sources`, `weeks`, `weeks_with_data`, `deficit`, the
deficit card of that period with the fields below, null when its weigh-ins
do not suffice, `goal_aim_kcal`, the kcal per day the period's balance is
compared with, even without a deficit card: with the goal `lose` the
effective mean of today's week for `28d`, else the set `goal_kcal`, null
without a goal, and `goal_days`, for `28d` with the goal `lose` the
effective deficit of each day of today's week by date, else null; #4580),
`strength` (the day's strength sessions with `rpe`, local first, the
`met` it set and `kcal`, #3530), `flagged` (meals marked as estimated: `days` in
the latest window, `unflagged` from the latest window without any
flagged day or null, `corrected` with the learned per-entry correction
or null, `bias_pct` and `bias_band_pct` or null), `basis` (`days`, `complete_days`,
`flagged_days`, `weighins`, `insufficient` (`intake_days`, `weighins`,
`weight_span`, `logged_span` when the logged days span too little,
#3667, or null), `windows_with_estimate`,
`rmr_source`, and `neat` with `days`, `steps_per_day`,
`session_steps_per_day`, `floors_per_day`, `step_length_m` and
`step_length_source` (`walks` or `height`) of the shown day, whose steps,
floors and sessions price the source rows' NEAT, or null without steps;
the windows take each day's own NEAT, #3395, #3618), `body` (the formula
rows' body fat: `source`
`skinfold`, `device` or `profile` in this order, its `label`, `date` (null
for the profile), `body_fat_pct` and `lean_mass_kg`, or null; a skinfold or
device value counts from 90 days before up to a day after `end`) and
`skinfold_missing` (why the formula rows are empty: `no_skinfold`,
`skinfold_too_old`, `no_birth_year`, `no_weight` or `invalid`; null with a
body), and `goal` (#3547; null without the profile's `energy_goal`):
`goal`, `goal_kcal` (as set, 0 for `hold`), `effective_kcal` (the day's own
deficit: with the goal `lose` the week's schedule, else `goal_kcal`),
`reason` (`kind` `key_session_tomorrow` with its `unit` `name` and
`sport`, `competition` with `in_days`, `balance`, `availability` or
`none`), `week` (the Monday-based week of `day`, null unless the goal is
`lose`: `days` with `date`, `deficit_kcal`, `protected`, `reason` and
`below_30` (the deficit puts that day under 30 kcal per kg fat-free mass
of energy availability; null without a fat-free mass);
`capped`, true when a day's cap, 1.5 times `goal_kcal` or the energy
availability floor, held its deficit down so the week's deficit shrank;
`mean_kcal`, the effective mean; #4580), `source` (`outlined`; null without its
total), `total_kcal` (that row's `total_kcal` of `day`), `target_kcal`
(the total minus the day's deficit or plus the surplus), `eaten_kcal` (the
day's logged kcal) and `remaining_kcal` (target minus eaten, negative
above it; null without a total), and `deficit` (#3548; the latest
window's energy per day from the body stores, null when its weigh-ins
do not suffice; logged meals are not needed, #3603): `days`, `deficit_kcal` (negative for a surplus) with its 95 %
`band_kcal`, `method` (`measured` when measurements weigh in the fat
share, else `prior`), `fat_share` (`share_pct`, `prior_pct` and
`measured_pct`, the measurements' weight, #3555), `span_days`,
`weight_start_kg`, `weight_end_kg` (the means of the weigh-ins in the
first and last 7 days, 14 for 3 and 6 months, with `edge_weighins`
their counts; the line's ends, and `edge_weighins` null, where the
edges do not come apart; #3739),
`weight_change_kg` (their change, which the fat change is a share of,
#3618), `kcal_per_kg` (per kg of weight change at the blended share,
#3618), `fat_pct_start` (the first
measurement used, else null), `fat_pct_end` (the last one, else the
latest skinfold or null), `fat_date_start` and `fat_date_end` (their
days; only readings of the period are compared, so a first reading
before the period gives null `fat_pct_start` and `fat_date_start`, and
`fat_last_only` is true when the last one lies before it too, #4037),
`weight_last_kg` (the window's last weigh-in), `weight_date_start` and
`weight_date_end` (the edges' mean days, else the first and last
weigh-in, #3704, #3739), `fat_change_kg`, `fat_share_pct` (of the
weight change, null below 0.05 kg), `stored_kcal` (over the span),
`uncertainty` (`fat_share`, `weight_scatter`, or `unstable` when
overlapping windows contradict each other, #3614), `total_kcal` (the window's
expenditure, null without enough logged meals) with
`expenditure_missing` (then its reason, such as `intake_days`, else
null), `device_total_kcal` and `goal` (`goal`, `goal_kcal`, `effective_kcal`
(the aim: with the goal `lose` the effective mean of today's week for the
28 days, whichever day is shown, the set `goal_kcal` for longer periods
and for other goals; #4580) and
`status` `in` within 150 kcal per day of the aim either way, else
`under` or `over`, and `distance` `near` (within 150), `mid` (within
350) or `far` (#3606); null without a goal), `projection` (#4593; the
28-day weight line run to the next A competition: `kg` with `band_kg`,
its 95 % band, `date` and `competition`; only for 4 weeks with an energy
goal, null without an A competition within 84 days or enough data),
`estimated_intake` (#3604;
null with enough logged days or without a store): `kcal` with its 95 %
`band_kcal` (the calibrated Katch-McArdle expenditure less the stored
energy, both null when `missing` names why: `calibration`,
`calibration_age` (over 63 days), `weight_change` (over 4 %),
`activity_change` (over 30 %), `body` or `activity`), and the last
calibrating window's `calibration_end` with `calibration_age_days`, and `wellness` (#3530; where Garmin's summary of `day` stands,
null when it is finished or names no end): `as_of` (`HH:MM`, its wellness
end) and `behind` (true when a session of the day ends after it, so the
summary's steps and active kcal leave it out; today every row's everyday
is then the summary's so far without the sessions that start after its end,
pending while it ends inside one, #4457). `fit_scale` holds `28d` and
`91d`; `period=182d` or `period=365d` adds that period (6 or 12 months)
with its own read, which no other request pays for (#3711).

Errors: 400 "Das Datum fehlt oder ist ungültig."; 400 "Der Tag liegt in
der Zukunft.".

### `GET /api/body/skinfolds`

Request: no query, no body.

Response: 200 with `measurements` (at most 20, each with `date`, `sex`
`male` or `female` as the sites tell, `folds_mm` as `{site, label, mm,
readings}` in protocol order, `mm` the median of the site's `readings`, and
`body_fat_pct` by Jackson-Pollock and Siri, null without a birth year in
the profile; `age_outside_fit` true when the age lies outside the
equation's fitted range), `birth_year_known`, `sites` (the sites per sex)
and `repeatability` (#3556: `repeat_sites` with two or more readings,
`needed_sites` and `sd_pct`, one measurement's body fat SD in percentage
points, null until enough sites have repeats).

Errors: none beyond the common ones.

### `PUT /api/body/skinfolds`

Request: JSON body `{"date": "YYYY-MM-DD", "folds_mm": {site: number or
[number, ...]}}` with exactly the sites `chest`, `abdomen`, `thigh` (men)
or `triceps`, `suprailiac`, `thigh` (women), each one to three readings of
2 to 80 mm (comma decimals allowed); the site's value is their median
(#3556).
The date must not be in the future.

Response: 200 as `GET /api/body/skinfolds`.

Errors: 400 "Das Messdatum fehlt oder ist ungültig."; 400 "Das Messdatum
darf nicht in der Zukunft liegen."; 400 "Bitte genau drei Stellen messen:
Brust, Bauch, Oberschenkel oder Trizeps, Hüfte, Oberschenkel."; 400 "Jede
Hautfalte braucht einen Wert in mm."; 400 "Eine Hautfalte muss zwischen 2
und 80 mm liegen.".

### `PUT /api/body/skinfolds/remove`

Request: JSON body `{"date": "YYYY-MM-DD", "confirmed": true}`.

Response: 200 as `GET /api/body/skinfolds`.

Errors: 400 "Das Löschen einer Messung muss bestätigt werden." unless
`confirmed` is `true`; 400 "Das Messdatum fehlt oder ist ungültig."; 404
"Für diesen Tag gibt es keine Hautfaltenmessung.".

### `GET /api/body/weight`

Request: no query, no body.

Response: 200 with `entries` (every active one, each `date` and `kg`).

Errors: none beyond the common ones.

### `PUT /api/body/weight`

Request: JSON body `{"date": "YYYY-MM-DD", "kg": number}`, 30 to 300 kg
(comma decimals allowed). The date must not be in the future. A repeated
`Idempotency-Key` header (UUID) answers the stored result and writes
nothing; the same key on another path answers 409.

Response: 200 as `GET /api/body/weight`, plus `remote` (the Garmin
Connect outcome, `running` while its push runs) and `remote_wahoo`
(`running`, `off` or `pending`); the sync status follows a running push.

Errors: 400 "Das Datum fehlt oder ist ungültig."; 400 "Das Datum darf
nicht in der Zukunft liegen."; 400 "Das Gewicht braucht einen Wert in
kg."; 400 "Das Gewicht muss zwischen 30 und 300 kg liegen.".

### `PUT /api/body/weight/remove`

Request: JSON body `{"date": "YYYY-MM-DD", "confirmed": true}`.

Response: 200 as `GET /api/body/weight`.

Errors: 400 "Das Löschen eines Gewichts muss bestätigt werden." unless
`confirmed` is `true`; 400 "Das Datum fehlt oder ist ungültig."; 404
"Für diesen Tag gibt es kein eingetragenes Gewicht.".

### `GET /api/bootstrap`

Request: no body.

Response: 200 with the bounded, local-only projection of
`PublicBootstrapService.read`, read from one database snapshot. Top-level
keys include `state_versions`, `app`, `messages`, `planned`, `calendar`,
`profile`, `competitions`, `planning`, `external_calendar`, `garmin`,
`intervals`, `wahoo`, `sync`, `sync_settings`, `model`, `service_tier`,
`thinking_level`, `configured`, `credentials`, `usage` and
`provider_status`. Lists that have their own route (`library`,
`activities`, `checkins`) are empty.

Errors: none beyond the common ones.

### `GET /api/briefing`

Request: no parameters.

Response: 200 `{"as_of", "open_kinds", "items"}`. `items` holds each kind
(`sessions_without_feedback`, `session_analysis`, `missed_units`,
`moved_units`, `threshold_offers`, `stale_thresholds`, `infection_hint`,
`sync_conflicts`, `failed_jobs`, `units_not_pushed`, `incomplete_products`,
`energy_gaps`, `maintenance_due`) as `{"status", "count", "samples",
"read", "screen"}`: `status` `ok`, `not_covered` (no source answers the
kind) or `unavailable` (its source failed), both without a count and
never zero; `samples` at most 5 identifiers; `screen` the route hash that
owns the kind; `open_kinds` the kinds with a count above zero.

Errors: none beyond the common ones.

### `GET /api/change-history`

Request: optional query `limit` (1 to 100, default 30) and `cursor` (the
`next_cursor` of the previous page; an unreadable one starts at the
newest entry). Only the last 180 days are kept, at most 1,000 entries.

Response: 200 `{"changes", "next_cursor", "limit"}`. Each change holds
`id`, `entity_type`, `entity_id`, `action` (`create`, `update`, `delete`
or `undo`), `source` (`coach` for a change a Coach tool round
records, `local` for the app's own, `undo` for an undo, other values name
their producer; entries from before this field was set read `local`), `created_at`, the hashes, `diff.fields` (changed field names
only), `remote_sync`, `line` (the readable change), `can_undo` (a
create, update or delete that is still its record's newest entry) and
`undoable: false` for an entry that is never undone. `next_cursor` is
`null` on the last page. The entry's `id` and `after_hash` are the
`change_id` and `expected_current_hash` of `POST /api/change-history/undo`.

Errors: none beyond the common ones.

### `POST /api/change-history/undo`

Request: JSON body `{"change_id": string, "expected_current_hash": string,
"activity_id": string}`. `change_id` is the change-history entry (36
characters, `0-9`, `a-f`, `-`); `expected_current_hash` is the hash from the
undo preview and is required, a missing or different one answers 409;
`activity_id` is optional and only used for `activity_feedback` entries.

Response: 200 `{"status": "undone", "change_id": string, "entity_type":
string, "entity_id": string, "remote_untouched": true}`; for
`activity_feedback` with a string `activity_id` also `session_rpe_load`
(omitted if it cannot be read).

Errors: 400 "Ungültige Änderungshistorie-ID."; 404 "Änderung nicht
gefunden."; 409 "Eine Undo-Aktion kann nicht erneut zurückgenommen
werden."; 400 "Ein Export an einen Anbieter lässt sich nicht zurücknehmen.";
400 "Diese Änderung lässt sich nicht mehr zurücknehmen."; 409 "Die lokale
Änderung wurde inzwischen weiter geändert; Undo wurde abgebrochen."; 400
"Unbekannte lokale Änderung.".

### `POST /api/change-history/undo-batch`

Request: JSON body `{"changes": [{"id": string, "after_hash": string}]}`, 1
to 400 entries as the write's response listed them.

Response: 200 `{"status": "undone", "count", "remote_untouched": true}`. All
changes are restored in one transaction or none.

Errors: 400 "Ungültige Änderungsliste."; the errors of the single undo for a
change that is gone or was edited since (409, nothing is restored).

### `POST /api/change-history/undo-turn`

Request: JSON body `{"client_turn_id": string}`, 1 to 120 characters.

Response: 200 `{"status": "undone", "client_turn_id": string,
"coach_changes": object, "remote_untouched": true}`; `coach_changes` is the
turn's change summary with `undone_at` set. All changes are restored in one
transaction or none.

Errors: 400 "Ungültiger Coach-Auftrag."; 404 "Coach-Antwort nicht
gefunden." for an unknown or unfinished turn; 409 "Diese Coach-Antwort hat
nichts geändert."; 409 "Diese Coach-Änderungen wurden bereits
zurückgenommen."; 409 "Diese Coach-Änderungen können nicht gesammelt
zurückgenommen werden."; 409 "Die lokale Änderung wurde inzwischen weiter
geändert; Undo wurde abgebrochen." when a record changed since the turn.

### `POST /api/chat/cancel`

Request: JSON body `{"operation_id": string}`; `operation_id` is optional
and names the attached stream or background turn to cancel.

Response: 200 `{"status": "cancelling", "operation_id": string}` when
running work of this session was signalled, `{"status": "not_running"}`
when there is none.

Errors: 409 "Die angegebene Coach-Anfrage ist nicht mehr aktiv." when
`operation_id` differs from the attached stream's.

The route is not held back by maintenance mode. 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `GET /api/chat/history`

Request: query `cursor` (optional, the `next_cursor` of the previous page),
`limit` (optional, default 100, clamped to 1..100) and `q` (optional search
text, trimmed to 200 characters, substring match on the message content).
No body.

Response: 200 with `generation` (chat generation, changes on a reset),
`messages` (one page, oldest first, going back from the cursor; each has
`id`, `role`, `content`, `created_at` and, when present, `client_turn_id`,
`attachment_names`, `coach_changes`, `coach_failed`, `coach_cancelled`, `coach_failure_reason`, `coach_request_kind`, `coach_model`),
`proposed_actions` (this session's open Coach proposals, at most 30),
`next_cursor` (null on the last page), `limit` and `search`.

Errors: 400 `invalid_page_cursor` "Ungültiger Cursor." when `cursor` is not
a cursor this route returned. 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `GET /api/chat/receipt`

Request: query `client_turn_id` (required, 1 to 120 characters). No body.

Response: 200 with the stored receipt of that turn of this session, without
its `session_key`: fields such as `status`, `mode`, `phase`, `operation_id`,
`plan_scope`, `model`, `command_receipts` and `change_summary`, plus
`client_turn_id` and `proposed_actions` (the turn's proposals as stored now,
`status` `expired` once past `expires_at`).

Errors: 400 `invalid_client_turn` "Ungültige Coach-Auftragskennung." when
`client_turn_id` is missing or longer than 120 characters; 404
`command_not_found` "Coach-Auftrag nicht gefunden."; 403
`command_scope_denied` "Dieser Coach-Auftrag gehört zu einer anderen
Sitzung." when another session started the turn. 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `POST /api/chat/reset`

Request: JSON body `{"confirmed": true}` (required); body limit 28 000 000
bytes. Running Coach turns are cancelled first.

Response: 200 `{"status": "ok", "generation": string,
"remote_conversation_deleted": null | false, "message": string}`; `null`
means the remote conversation is deleted in the background.

Errors: 400 `confirmation_required` "Das Zurücksetzen muss bestätigt werden."
unless `confirmed` is `true`; 409 `chat_reset_timeout` "Die laufende
Coach-Anfrage wird noch beendet. Bitte den Chat gleich erneut
zurücksetzen." when the running turn does not stop in time. 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `GET /api/chat/status`

Request: no query, no body.

Response: 200 `{"status": "idle", "operation_id": null}` without Coach
work; `{"status": "running", "operation_id": string}` while a stream is
attached; for a durable background turn also `mode` `background`, `phase`
and `plan_scope`.

Errors: none beyond the common ones. 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `POST /api/chat/stream`

Request: JSON body `{"message": string, "client_turn_id": string,
"request_kind": string, "attachments": array}`; body limit 28 000 000 bytes.
`client_turn_id` is required, at most 120 characters; sending the id of a
turn this session already queued returns that turn instead of a new one.
`message` is trimmed, 1 to 12 000 characters; it may be empty only with
`attachments`, then it becomes "Bitte analysiere die angehängten Dateien.".
`request_kind` is optional: `morning_checkin`, `session_analysis`,
`progress_review`, `block_review`, `plan_week`, `plan_block` or
`adjust_week`. `attachments` is optional, up to 4 objects
`{"name": string, "data": base64 string}` (name 1 to 160 characters without
`/` or a backslash, at most 5 MB each) of GPX, FIT, PNG, JPEG or WebP files.

Response: 200 `text/event-stream`; the response ends after the final event.
Events: `started` `{operation_id}`; `delta` `{text}` (a chunk of reply text);
`heartbeat` `{operation_id}` every 15 s while the turn is queued or running;
`completed` the turn receipt (as `GET /api/chat/receipt`); `background`
`{operation_id, ...}` when the turn goes on without this stream (already
queued, or maintenance is pending); `error` `{reason, message}`. A closed
connection does not cancel the turn.

Errors: before the stream opens, as JSON: 400 `invalid_client_turn`
"client_turn_id ist für Coach-Nachrichten erforderlich." and 409
`chat_already_running` "Für diese Sitzung läuft bereits eine
Coach-Anfrage." when a stream of this session is attached. Once open, a
failure is an `error` event: `invalid_request_kind` "Unbekannte
Coach-Schnellaktion."; `invalid_attachment` "Ungültiger Anhang. Erlaubt: bis
zu 4 GPX-, FIT-, PNG-, JPEG- oder WebP-Dateien mit je höchstens 5 MB.";
`attachment_request_too_large` "Die Anhänge sind zusammen zu groß für eine
Coach-Anfrage. Bitte sende weniger oder kleinere Dateien.";
`invalid_chat_message` "Die Coach-Nachricht ist leer oder zu lang.";
`invalid_client_turn`
"client_turn_id muss eine begrenzte, nicht leere Kennung sein.";
`chat_already_running` "Für diese Sitzung läuft bereits eine Coach-Anfrage."
when another turn of the session is queued or running;
`client_turn_in_progress` "Diese Coach-Nachricht wird bereits verarbeitet.";
`command_scope_denied` "Dieser Coach-Auftrag gehört zu einer anderen
Sitzung."; `attachment_storage_quota` "Der lokale Speicher für Chat-Anhänge
ist ausgeschöpft. Entferne alte Chat-Daten, bevor du weitere Bilder
sendest."; `internal_error` "Interner Serverfehler.". 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `GET /api/checkins`

Request: query `date` (`YYYY-MM-DD`, required).

Response: 200 `{"checkin"}`; `checkin` is the stored day (scores, texts,
`day_status`, `tag_answers`, `complaints`), `null` when the day has none.

Errors: 400 "Das Datum des lokalen Feedbacks ist ungültig." for a missing
or malformed `date`.

### `POST /api/checkins`

Request: JSON body like the Coach tool `save_checkin`: `checkin_date`
(`YYYY-MM-DD`, default today, never later than today), `day_status`
(`unknown`, `rest` or `pause`), `tag_answers` (`travel`, `late_meal`,
`high_stress`, each `true` or `false`), `complaints` (up to 8 of `area`,
`side` and `severity` 0 to 10; an empty list removes them), the whole
numbers `soreness`, `stress`, `motivation`, `session_rpe` (0 to 10) and
`available_minutes` (0 to 1440), and the texts `day_form`, `illness`,
`pain`, `availability_notes`, `notes`. An omitted field keeps its stored
value; `clear_fields` lists the fields (scores, minutes and texts) to
empty. Nothing is written remotely; planning reads illness and rest from
the check-in as before.

Response: 200 `{"status": "ok", "stored_locally": true, "checkin",
"change"}`; `checkin` is the stored day, `change` the undo reference
(`null` when nothing changed).

Errors: 400 for a value outside its limits or an unknown field value,
with the German text of the Coach tool.

### `POST /api/coach/actions/cancel`

Request: JSON body `{"proposal_id": string}`, as for confirming.

Response: 200 `{"status": "cancelled", "proposal_id": string}`; its token,
if any, stops working.

Errors: 400 "Ungültige Aktionsvorschau." for a malformed id; 409 "Die
Aktionsvorschau ist nicht mehr offen." when the proposal is not of this
session or is no longer `preview` or `ready`. 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `POST /api/coach/actions/confirm`

Request: JSON body `{"proposal_id": string}`, the `id` of an open proposal
of this session (36 characters, `0-9`, `a-f`, `-`).

Response: 200 `{"status": "ready", "action_token": string,
"proposed_action": object}`. The token is shown once and is what
`POST /api/coach/actions/execute` takes; `proposed_action` has `id`,
`action_type`, `target_system`, `object_ids`, `diff`, `payload_hash`,
`expires_at` and `status`. Confirming a `ready` proposal again issues a new
token.

Errors: 400 "Ungültige Aktionsvorschau." for a malformed id; 404
`proposal_unavailable` "Aktionsvorschau nicht gefunden."; 409
`proposal_used` "Die Aktionsvorschau wurde bereits verwendet." or "Die
Aktionsvorschau wurde bereits bestätigt."; 409 `proposal_expired` "Die
Aktionsvorschau ist abgelaufen.". 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `POST /api/coach/actions/execute`

Request: JSON body `{"action_token": string, "payload_hash": string}`.
`action_token` is required, the token from the confirmation (at least 32
characters, single use). `payload_hash` is optional and, when sent, must
equal the proposal's `payload_hash`.

Response: 200 with the action's result: for `undo_change` the undo result
(`status` `undone`, ...); for a local Coach write the tool result with `ok`
`true` and `status` `applied`; for a remote Coach write the tool result,
with `sync_job_ids` when sync jobs were queued.

Errors: 400 "Ungültiges Coach-Aktionstoken." for a token shorter than 32
characters; 409 `proposal_invalid` "Das Coach-Aktionstoken ist ungültig,
abgelaufen oder bereits verwendet."; 409 `proposal_expired` "Das
Coach-Aktionstoken ist abgelaufen."; 409 `proposal_payload_changed` "Der
bestätigte Aktions-Payload wurde verändert."; 409 `proposal_used` "Das
Coach-Aktionstoken wurde bereits verwendet."; 400 `unknown_coach_action`
"Unbekannte Coach-Aktion."; 409 when the proposal's origin no longer checks
out, "Der freigegebene Coach-Auftrag ist ungültig.", "Der freigegebene
Coach-Auftrag ist nicht mehr gültig.", "Der freigegebene Coach-Auftrag
gehört nicht mehr zu dieser Sitzung." or "Der ursprüngliche Nutzerauftrag
ist nicht mehr verfügbar."; 503 "Die Coach-Aktionsausführung ist nicht
verfügbar.". Validation errors of the underlying write are passed through. 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `PUT /api/competitions`

Request: JSON body with `id` (an existing competition's UUID to update,
absent to create) and the fields `name`, `event_date` (`YYYY-MM-DD`),
`starts_at_local` (`YYYY-MM-DDTHH:MM` on that day, or empty), `sport`
(`Ride`, `VirtualRide`, `Run` or `WeightTraining`), `priority` (`A`, `B`
or `C`), `distance`, `target`, `planned_duration_s` (whole seconds, 0 to
604800, or null), `location`, `course_profile` and `notes`. On an update a
field not sent keeps its value and an empty one clears it; `sport` not
sent keeps sport, environment and detail. A new competition on the day of
a stored one of its sport is created anyway: the athlete chose it. Nothing
is written to Intervals.icu; the competition waits for the athlete's own
sync.

Response: 200 `{"status": "created" | "updated", "competition": object,
"competitions": object[], "change": object | null}`; `change` is the undo
reference (`id`, `entity_type`, `action`, `after_hash`) for
`POST /api/change-history/undo`, null when nothing changed.

Errors: 400 "Jeder Wettkampf benötigt einen Namen."; 400 "Der
Startzeitpunkt des Wettkampfs muss ein gültiges Datum sein."; 400
"Startzeit und Wettkampftag passen nicht zusammen: ..."; 400 "Die
Kategorie für ... muss RACE_A, RACE_B oder RACE_C sein."; 400 "Die
Wettkampfdauer muss zwischen 0 und 604800 Sekunden liegen."; 400 "Es können
maximal 20 anstehende Wettkämpfe gespeichert werden."; 400 "Ungültige lokale
Wettkampf-ID."; 404 "Wettkampf nicht gefunden.".

The route exists only where the competition service is configured.

### `PUT /api/competitions/remove`

Request: JSON body `{"id": "<competition UUID>", "confirmed": true}`.

Response: 200 `{"status": "deleted", "competition_id": string,
"remote_sync_pending": boolean, "competitions": object[], "change": object
| null}`; `remote_sync_pending` is true when a linked Intervals.icu event
waits for the athlete's next sync to be removed (nothing is deleted there
now); `change` as for `PUT /api/competitions`.

Errors: 400 "Das Löschen eines Wettkampfs muss bestätigt werden." unless
`confirmed` is `true`; 400 "Ungültige lokale Wettkampf-ID."; 404 "Wettkampf
nicht gefunden.".

The route exists only where the competition service is configured.

### `GET /api/competitions/{id}/race-plan`

Request: path `id`, the competition id; no body.

Response: 200 with `ok` and `race_plan`: `competition_id`,
`method_version`, `duration` (`seconds`, `source` `target` or
`planned_duration`; null when unknown), `pacing` (`status` `ready` with
`method` `equal_effort` or `power_variation`, `sections_from`,
`profile_rejected`, `sections` and for cycling `target_w`, or
`unavailable` with `reason` `sport`, `distance` or `duration`) and
`carbohydrates` (`source`, `during`, `before`, `weight`) and `weather`
(`status` `ready` with the stored race-day `day`, `name`, `country` and
`fetched_at`, or `no_location`, `not_in_horizon`, `pending`,
`not_found` or `unavailable`). It changes no state and calls no
provider: only the weather sync job fetches race-day forecasts.

Errors: 404 `competition_not_found` "Dieser Wettkampf ist lokal nicht
vorhanden." when the id is unknown.

### `POST /api/competitions/{id}/resolve`

Request: path `{id}`, the competition's local id; JSON body `{"strategy":
"keep_local" | "adopt_remote", "confirmed": true}` and no other field.
`adopt_remote` replaces the local values with the remote ones for good, so
it needs `confirmed: true`; `keep_local` marks the local values to win at
the next explicit send.

Response: 200 `{"ok": true, "status": "resolved", "strategy",
"competition", "competitions"}`.

Errors: 400 "Ungültige Konfliktstrategie." or "Unbekannte Felder: …"; 409
`confirmation_required` "Das Übernehmen muss bestätigt werden." for
`adopt_remote` without `confirmed`; 404 "Wettkampf nicht gefunden."; 409
"Für diesen Wettkampf liegt kein offener Synchronisierungskonflikt vor."; 409
"Das Remote-Event kann nicht übernommen werden." when the event is gone.

### `GET /api/context-preview`

Request: no query, no body.

Response: 200 with `generated_at`, `snapshot_truncated`,
`snapshot_compacted`, `assembly`, `conversation`, `chat_prompt`,
`structured_athlete_context`, `latest_activities`, `projection`,
`context_text` and `local_training_library` (built by
`CoachContextPreviewService.preview`). It changes no state.

Errors: none beyond the common ones. 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `GET /api/diagnostics`

Request: no body.

Response: 200 with the redacted report of `DiagnosticReportService.report`,
read from one database snapshot. Top-level keys include `generated_at`,
`app`, `runtime`, `configuration`, `openai`, `coach_commands`, `sync`,
`garmin`, `wahoo`, `provider_freshness`, `external_calendar`, `database`,
`recovery_copies`, `curve_build`, `plan_sync`, `garmin_strength_push`, the `canonical_*` sections, `logs` (recent warnings, errors
and INFO entries), `debug_capture` (status and captured request and
response shapes) and `note`. A section that cannot be built is
`{"status": "unavailable"}`.

Errors: none beyond the common ones.

### `POST /api/diagnostics/delete`

Request: no body.

Response: 200 with `ok` (`true`) and `entries` (`0`): the captured
technical diagnostic entries are emptied.

Errors: 500 "Diagnose konnte nicht gelöscht werden." when clearing fails.

### `POST /api/equipment`

Request: JSON body of at most 16 KiB with the item fields `id` (omit to
create), `expected_revision` (required with `id`), `name`, `sport`,
`environment`, `kind` (`shoes`, `bike`, `component`, `other`), `status`
(`active` or `archived`), `parent_id`, `start_date` (YYYY-MM-DD),
`initial_distance_km`, `initial_hours`, `maintenance_km`,
`maintenance_hours`, `lifetime_target_km`, plus `confirmed`; no other
key. Every save with `status` `archived` (retiring, or editing an item
that stays retired) needs `"confirmed": true`.

Response: 200 `{"ok": true, "stored_locally": true, "equipment": {...},
"change"}`; `change` is the undo reference.

Errors: 400 "Ungültige Ausrüstung." for an unknown key or a body that is
not an object; 400 "Name, Sport, Art oder Status der Ausrüstung
ungültig."; 400 "Startdatum oder Ausrüstungs-ID ungültig."; 400
"Ausrüstungsbeginn liegt außerhalb des gültigen Zeitraums."; 400
"Ausrüstungszähler oder Wartungsintervall ungültig."; 404 "Ausrüstung
nicht gefunden." for an unknown `id`; 409 "Ausrüstung geändert; neu
lesen." for a stale `expected_revision`; 409 "Das Ausmustern muss
bestätigt werden." for an unconfirmed save with `status` `archived`; 409 "Höchstens 100
Ausrüstungsgegenstände." for a new item beyond the 100th.

### `POST /api/equipment/assignment`

Request: JSON body of at most 16 KiB, exactly `{"activity_id": string,
"equipment_id": string | null}` for a session (#2879) or
`{"planned_unit_id": string, "equipment_id": string | null}` for a
planned unit (#3011); `null` records "Keiner", which also overrides
Garmin's gear links. A planned unit's choice changes nothing of the unit
itself and reaches no provider.

Response: 200 `{"ok": true, "stored_locally": true, "assignment":
{"activity_id" or "planned_unit_id", "equipment_id", "observed_at"},
"change"}`; `change` is the undo reference.

Errors: 400 "Aktivität und Ausrüstung sind erforderlich." for another
body shape; 404 "Kanonische Aktivität nicht gefunden." for an unknown
session; 404 "Geplante Einheit nicht gefunden." for an unknown or deleted
planned unit; 400 "Aktive passende Hauptausrüstung erforderlich." for an
unknown item or one that is archived, a component, unresolved or of
another sport.

### `POST /api/equipment/maintenance`

Request: JSON body `{"equipment_id": string, "date": "YYYY-MM-DD", "notes":
string}` and no other key; `notes` is optional and cut to 1000 characters.
The date must not be before the item's `start_date` or in the future.

Response: 200 `{"ok": true, "stored_locally": true, "maintenance": {"id",
"equipment_id", "date", "notes", "distance_km", "observed_at"}, "change"}`;
`change` is the undo reference. `distance_km` is the item's usage so far,
`null` for a past date of a Garmin-linked item.

Errors: 400 "Ungültige Wartung." for an unknown body key; 400
"Wartungsdatum ungültig." for a `date` that is not an ISO date; 400
"Wartungsgegenstand oder Datum ungültig." for an empty or unmatched
`equipment_id` or a date outside the item's range; 404 "Ausrüstung nicht
gefunden." for a non-empty unknown `equipment_id`.

### `GET /api/equipment/planned`

Request: query `unit_id` (the planned unit's local id, at most 200
characters); no body.

Response: 200 `{"options": [{"id", "name"}], "assigned", "explicit",
"effective", "suggested"}`: the active main items of the unit's sport,
its own choice (`explicit` true even for "Keiner"), the rule's item for
its kind and day as `effective` `{"equipment_id", "source": "rule"}`
when it has no own choice, else null, and the item the athlete last chose
for a session of the same sport pair. It changes no state.

Errors: 400 "Geplante Einheit ist erforderlich." for a missing or too
long id; 404 "Geplante Einheit nicht gefunden." for an unknown or deleted
unit.

### `POST /api/equipment/rules`

Request: JSON body of at most 16 KiB, exactly `{"kind": string,
"equipment_id": string | null, "expected_revision": integer}`. `kind` is
`run:intervals`, `run:long`, `run:easy`, `run:race`, `ride:indoor` or
`ride:outdoor`; `null` sets no default from today on; `expected_revision`
is the rule's current revision, 0 before its first save.

Response: 200 `{"ok": true, "stored_locally": true, "rule": {"kind",
"revision", "history": [{"from", "equipment_id"}]}, "change"}`; `change`
is the undo reference. Sessions before today keep their equipment.

Errors: 400 "Art und Ausrüstung der Regel sind erforderlich." for another
body shape or kind; 400 "Aktive passende Hauptausrüstung erforderlich."
for an unknown item or one that is archived, a component, unresolved or
of another sport; 409 "Regel geändert; neu lesen." for a stale revision.

### `POST /api/equipment/rules/apply`

Request: JSON body of at most 16 KiB, exactly `{"kind": string,
"confirmed": true}` after the athlete confirmed the preview.

Response: 200 `{"ok": true, "stored_locally": true, "count", "change"}`;
`count` sessions got the item, written in chunks of at most 200 per
transaction; `change` undoes the whole apply (null when nothing was
written). A session chosen since the preview keeps its choice. When the
item stops being active during the apply, the chunks written so far stay
and the answer adds `"stopped": "equipment_not_active"` with their count
and `change`.

Errors: 400 "Art der Regel ist erforderlich." for another body shape or
kind; 409 `confirmation_required` without `confirmed: true`; 409 "Für
diese Art ist keine Regel gesetzt."; 409 "Diese Regel wird gerade
angewendet." while an apply of the same kind runs.

### `GET /api/equipment/rules/preview`

Request: query `kind` (a rule kind); no body.

Response: 200 `{"kind", "equipment_id", "count"}`: the rule's current
item and the sessions of that kind before the day it took effect that
have no own choice. It changes no state.

Errors: 400 "Art der Regel ist erforderlich." for an unknown kind; 409
"Für diese Art ist keine Regel gesetzt." without a rule.

### `POST /api/external-calendar/decisions`

Request: JSON body `{"uid": string, "occurrence_start": string|null,
"impact": "block"|"short"|"easy"|"none"|null}`. `occurrence_start` is the
event's `start_local` for one occurrence, or `null` for every occurrence
of the UID (which replaces their single decisions). `impact` `null`
removes the decision.

Response: 200 `{"uid", "occurrence_start", "impact", "undecided_upcoming",
"needs_replan", "replan_changes"}` after the adaptive preview was
recalculated; `undecided_upcoming` counts the events still without a
decision from today through 14 days ahead.

Errors: 400 "Ungültiger Termin." or "Ungültige Einordnung."; 404 "Termin
nicht gefunden." when no stored event has that UID and start.

### `POST /api/external-calendar/sync`, `POST /api/garmin/sync`, `POST /api/wahoo/sync`, `POST /api/weather/sync`

Request: registered for `/api/garmin/sync`, `/api/wahoo/sync`,
`/api/weather/sync` and `/api/external-calendar/sync`. Only
`/api/garmin/sync` reads a JSON object body (required, `{}` suffices):
optional `days` (integer, `-1` for all history or 1 to 90; default the
stored Garmin sync period), which is also stored as the new period. The
other three take no body.

Response: 202 with the queued job (as `GET /api/sync/jobs/{id}`: `id`,
`provider`, `type`, `status`, `progress`, `items`, ...), a `refresh` job
requested by `user`. Its payload holds `reason` (`manual` for Garmin and
Wahoo, `manuell` for the calendar and the weather), for Garmin the
applied `days`, and for the weather `force: true`.

Errors: 400 "Der Synchronisationszeitraum muss eine ganze Zahl sein." when
`days` is not an integer, or "Der Zeitraum für garmin muss -1 oder
zwischen 1 und 90 Tagen liegen." when it is out of range; 409
`not_configured` for Garmin ("Garmin ist nicht eingerichtet. Unter Mehr →
Anbindungen bei Garmin anmelden oder einen Schlüssel der Garmin Personal
API hinterlegen.") and Wahoo ("Wahoo ist nicht verbunden. Bitte Wahoo in
den Einstellungen verbinden.") when the provider is not set up.

### `GET /api/feedback`

Request: no query, no body.

Response: 200 with `checkins` (the latest 30 check-ins), `local_feedback`
(the check-in context) and `activity_feedback` (the activity feedback
context).

Errors: none beyond the common ones.

### `POST /api/garmin/disconnect`, `POST /api/garmin/login`, `POST /api/garmin/login/mfa`

Request: `POST /api/garmin/login` takes `{"email": string, "password":
string}`, each non-blank and at most 512 characters; the password is used
once, never stored. `POST /api/garmin/login/mfa` takes `{"code": string}`
of 4 to 10 digits. `POST /api/garmin/disconnect` reads no field (an empty
object).

Response: 200 `{"status", "connected", "source", "mfa_pending"}`. `status`
is `connected` or `mfa_required` (login, the challenge stays pending for 10
minutes until a code is submitted or a new login starts), `connected` (MFA)
or `disconnected`. Disconnect deletes the stored Garmin tokens and discards
a pending login; stored Garmin data is kept.

Errors: 400 "Ungültige Garmin-Eingabe." for a missing, non-string, blank
or too long `email`, `password` or `code`; 400 "Der MFA-Code ist ungültig.
Bitte erneut eingeben." for a `code` that is not 4 to 10 digits. Login: 422
"Garmin-Anmeldung fehlgeschlagen. Bitte E-Mail und Passwort prüfen." for
rejected credentials, 502 "Garmin ist derzeit nicht erreichbar. Bitte
später erneut versuchen." for any other Garmin failure, 502
"Garmin-Tokens konnten nicht übernommen werden." when the tokens cannot be
taken from the Garmin session. Login and MFA: 409 "Die Garmin-Anmeldung wurde
inzwischen getrennt oder neu gestartet." when a disconnect or newer login
superseded this one. MFA: 409 "Keine Garmin-Anmeldung mit MFA aktiv. Bitte erneut
anmelden." without a pending login, 409 "Die MFA-Anmeldung ist abgelaufen.
Bitte erneut anmelden." after expiry, 422 "Der MFA-Code ist ungültig.
Bitte erneut eingeben." for a wrong code (the login stays pending), 409
"Zu viele falsche MFA-Codes. Bitte die Garmin-Anmeldung neu starten." on
the fifth wrong code, which discards it.

### `GET /api/garmin/full-resync`, `GET /api/wahoo/full-resync`

Request: no body; registered for `/api/garmin/full-resync` and
`/api/wahoo/full-resync`, the path names the provider.

Response: 200 with `running`, `status` (progress text while
running, else null), `last_resync_at`, `last_error` and `outcome`
(null until a run of this process ends, then `operation_id`,
`status` and, after a failure, `reason`).

Errors: none beyond the common ones.

### `POST /api/garmin/full-resync`, `POST /api/wahoo/full-resync`

Request: JSON body `{"confirm": "FULL_RESYNC"}`, required. Registered for
`/api/garmin/full-resync` and `/api/wahoo/full-resync`; the path names the
provider.

Response: 202 with `status` (`"started"`), `source` (the provider id) and
`operation_id`; or 200 with `status` `"already_running"`, `source` and the
`operation_id` of the run in progress. Progress is read with the GET
route of the same path.

Errors: 400 "Zum vollständigen Resync muss FULL_RESYNC bestätigt werden."
when `confirm` is not `FULL_RESYNC`; 503 `not_configured` when the
provider is not set up: "Garmin ist nicht eingerichtet. Unter Mehr →
Anbindungen bei Garmin anmelden oder einen Schlüssel der Garmin Personal
API hinterlegen." or "Wahoo ist nicht verbunden. Bitte Wahoo in den
Einstellungen verbinden."

### `GET /api/garmin/own-workouts`

Request: `GET /api/garmin/own-workouts`, no query.

Response: 200 `{"status", "planned", "horizon_days", "check_id",
"surplus", "counts", "intervals_copies", "done", "removed", "total"}`.
`status` is `idle`, `checking` (a check waits for the next Garmin
refresh), `preview` (a check younger than 24 hours found `surplus`
workouts; `check_id` names it), `running` (`done` of `total` confirmed
workouts handled) or `clean`. `counts` splits the surplus into
`vergangen`, `doppelt` and `ohne_einheit`; `intervals_copies` counts
workouts that look like Intervals.icu uploads of the same units.
Without Garmin set up it answers only `{"status": "unconfigured"}` and
the card hides the section (a refusal would log a browser error).

Errors: none beyond the session check; it reads local state only.

### `POST /api/garmin/own-workouts/cancel`

Request: `POST /api/garmin/own-workouts/cancel`, no body.

Response: 200 with the view of `GET /api/garmin/own-workouts`; the
workouts not handled yet stay at Garmin and nothing is queued.

Errors: none beyond the session and CSRF checks.

### `POST /api/garmin/own-workouts/check`

Request: `POST /api/garmin/own-workouts/check`, no body. It queues a
Garmin refresh, after which the check reads Garmin; while a confirmed
clean-up runs, the check follows it and never adds to it.

Response: 202 with the view of `GET /api/garmin/own-workouts`.

Errors: 409 `not_configured` when Garmin is not set up.

### `POST /api/garmin/own-workouts/cleanup`

Request: `POST /api/garmin/own-workouts/cleanup` with `{"check_id":
string}` from the view's `preview`.

Response: 202 with the view (`running`); a Garmin refresh is queued and
each refresh removes at most 20 until all are handled.

Errors: 409 `garmin_cleanup_stale` "Diese Prüfung ist nicht mehr gültig;
bitte neu prüfen." for another, older than 24 hours or empty check; 409
`garmin_cleanup_running` "Die Bereinigung läuft noch." while one runs
(one without progress for 24 hours gives way to a newer check); 409
`not_configured` when Garmin is not set up.

### `GET /api/health`

Request: no body.

Response: 200 with `status` (`"ok"`) and `maintenance` (`active` boolean,
true during a restore; `running_operations` count).

Errors: none beyond the common ones.

### `POST /api/infection-hint/ill`

Request: JSON body `{"date": "YYYY-MM-DD", "symptoms": [id]}`, the day
of the answered note and the optional selected symptoms (ids of
`SYMPTOM_LABELS`, unknown ids are refused; stored with the check-in;
any symptom means rest only and holds the return after the pause
until two later check-ins have none).
Records illness in today's check-in like a
check-in or Coach turn: other answers stay and an earlier illness text
is kept, the new text joining it. Planning then pauses as for any
reported illness, through the adaptive preview and its approval.
Nothing is written remotely.

Response: 200 `{"status": "ok", "checkin", "change"}`; `checkin` is
today's stored check-in, `change` the undo reference (`null` when the
day already carried the text).

Errors: 409 "Der Infekt-Hinweis gilt für einen anderen Tag. Bitte die
Ansicht neu laden." when `date` is not the athlete's today.

### `POST /api/infection-hint/well`

Request: JSON body `{"date": "YYYY-MM-DD"}`, the day of the answered
note. Hides the hint for today in the calendar, the
Coach context and the planning brief; a hint on a later day shows again.
Nothing else changes.

Response: 200 `{"status": "ok", "dismissed": "YYYY-MM-DD"}`.

Errors: 409 "Der Infekt-Hinweis gilt für einen anderen Tag. Bitte die
Ansicht neu laden." when `date` is not the athlete's today.

### `POST /api/intervals/competitions/send`

Request: `POST /api/intervals/competitions/send`, no body. The competition
set at the moment of the press is the approval: its manifest is read and
sent as the job's `approval_manifest`.

Response: 202 with the queued `competition_push` job for `intervals` (as
`GET /api/sync/jobs/{id}`), requested by `user`, payload `reason`
`athlete_send`. A queued or running send of the same approval (the same
manifest) is returned instead of a second one; a send approving another
set gets its own job.

Errors: 409 `not_configured` "Intervals.icu ist nicht eingerichtet.
Zugangsdaten unter Mehr → Anbindungen hinterlegen." when Intervals.icu is
not set up. The queued job fails with 409 "Der Wettkampfbestand hat sich
seit der Freigabe geändert." when competitions changed before it ran.

### `GET /api/library`

Request: query `cursor` (opaque `next_cursor` of the previous page; an
invalid cursor is ignored and starts at the first page) and `limit`
(1 to 100, default 100; an unparsable value gives 100), `archived` (`1`
answers the archived templates instead, newest archive first, up to 100
in one answer without a cursor).

Response: 200 with `workouts` (active, undated library templates ordered
by sport, name and id, each with the derived `type` and, when Wahoo state
exists, `wahoo_state`), `next_cursor` (null on the last page) and
`limit` (the applied page size).

Errors: none beyond the common ones.

### `POST /api/library`

Request: JSON body with `name`, `description` (the workout text), `sport`,
`environment`, `duration_minutes` (5 to 1440), `target`, `session_focus`,
`strength_intensity`, `strength_structure`, `hr_cap` and `key_session`
(true or false for a run or ride, else null; #4580), and no other field. The entry stays local until the athlete syncs the library.

Response: 200 `{"status": "local", "local_id", "library_entry", "change"}`;
`change` is the undo reference.

Errors: 400 "Die Anfrage muss ein Objekt sein." or "Unbekannte Felder: …";
400 "Der Name der Einheit fehlt."; 400 for a duration outside the range, a sport the library does not take or
a workout text whose steps do not add up to the duration.

### `POST /api/library/{id}/archive`

Request: path `{id}`, the library entry's local id; JSON body
`{"confirmed": true}` and no other field. It runs the template `archive`
behind the Coach's `manage_training_templates`: the entry stays stored,
hidden from the library, and units planned from it stay unchanged.

Response: 200 `{"status": "local", "local_id", "change"}`; `change` is the
undo reference.

Errors: 409 `confirmation_required` "Das Löschen muss bestätigt werden."
without `confirmed: true`; 400 "Die Anfrage muss ein Objekt sein." or
"Unbekannte Felder: …" for another body; 400 for an id that is no UUID;
404 "Bibliothekseinheit nicht gefunden."; 409 "Geplante lokale Einheiten
werden im Kalender bearbeitet." for a planned unit.

### `GET /api/library/{id}/blocked-days`

Request: path `{id}`, the library entry id; query `dates`, up to 31 days as
`YYYY-MM-DD` separated by commas.

Response: 200 `{"blocked": {"YYYY-MM-DD": [name, ...]}}`: per day the names of
the calendar entries in the way; free days are left out.

Errors: 400 for an id that is no UUID; 404 "Bibliothekseinheit nicht
gefunden." for an unknown entry.

### `POST /api/library/{id}/delete`

Request: path `{id}`; JSON body `{"confirmed": true}` and no other field.
The Coach's template `delete`; the undo reference brings the entry back.

Response: 200 `{"status": "deleted", "local_id", "change"}`.

Errors: 409 `confirmation_required` "Das Löschen muss bestätigt werden."
without `confirmed: true`; 400 for an id that is no UUID; 404
"Bibliothekseinheit nicht gefunden."; 409 "Synchronisierte
Bibliothekseinheiten können nicht lokal gelöscht werden. Archiviere sie
stattdessen." for an entry a provider holds.

### `POST /api/library/{id}/restore`

Request: path `{id}`; JSON body `{}` and no other field.

Response: 200 `{"status": "local", "local_id", "library_entry", "change"}`.

Errors: 400 for an id that is no UUID; 404 "Bibliothekseinheit nicht
gefunden."; 409 for a planned unit.

### `POST /api/library/{id}/schedule`

Request: path `{id}`, the library entry's local id; JSON body `{"date":
"YYYY-MM-DD"}`, optionally `"plan_id"` (an active training plan the unit
joins; its period follows the unit) and `"accept_plan_findings"` (the codes
of blocking plan checks the athlete accepts, `illness_hard`), and no other
field. It runs the Coach's `apply_workout_library_plan` under the same plan
checks; the next explicit sync exports the new unit.

Response: 200 `{"status", "planned", "plan_check_notes", "change"}`:
`status` is `local`, or `already_planned` when the entry already sits on that
day (then without `change`); `planned` is the planned unit; `change` is the
undo reference.

Errors: 400 "Die Anfrage muss ein Objekt sein." or "Unbekannte Felder: …"
for another body; 400 for an id that is no UUID or a date that is no
JJJJ-MM-TT date; 404 "Bibliothekseinheit nicht gefunden." or
"Trainingsplan nicht gefunden."; 409 "Planung wegen bestehender
Kalendereinheiten nicht möglich: …" for a day the calendar rules out (reason
`calendar_event_open` when an appointment that still waits for its
classification is in the way); 409
`plan_not_available` for an archived plan; 409 `illness_hard` for a hard or
long unit within days of a reported illness (resend with
`accept_plan_findings`).

### `POST /api/library/{id}/update`

Request: path `{id}`, the library entry's local id; JSON body with the
fields of the create route; a missing field keeps its stored value.
Units planned from the entry stay unchanged.

Response: 200 `{"status": "local", "local_id", "library_entry", "change"}`.

Errors: as the create route; 400 for an id that is no UUID; 404
"Bibliothekseinheit nicht gefunden."; 409 "Geplante lokale Einheiten
werden im Kalender bearbeitet." for a planned unit.

### `POST /api/login`

Request: JSON body `{"password": string}`; no session or CSRF token. A
missing `password` counts as empty. Runs outside the maintenance gate.

Response: 200 with `status` (`"ok"`), `authenticated` (`true`) and `csrf`
(the CSRF token for the `X-CSRF-Token` header). `Set-Cookie` sets the
`ic_session` (HttpOnly) and `ic_csrf` cookies, both `SameSite=Strict` and
valid for 30 days.

Errors: 401 "Ungültiges Passwort." for a wrong password; 429 `rate_limited`
"Zu viele Anmeldeversuche. Erneut versuchen in etwa N Sekunden." after 5
failed attempts within 15 minutes from one client address (only failed
attempts count); 503 "Die sichere App-Konfiguration ist unvollständig."
when the secure configuration is incomplete.

### `POST /api/logout`

Request: no body.

Response: 200 with `status` (`"ok"`); `Set-Cookie` clears the `ic_session`
and `ic_csrf` cookies. The stored session is deleted.

Errors: none beyond the common ones.

### `GET /api/logs`

Request: query `limit` (1 to 500, default 200; a non-integer value gives
200).

Response: 200 with `entries`, the last `limit` redacted entries of the
active log file in log order (objects such as `timestamp`, `level`,
`event`, `message`).

Errors: none beyond the common ones.

### `POST /api/logs/delete`

Request: no body.

Response: 200 with `ok` (`true`) and `cleared` (whether a log file
existed): the rotated log files are removed and the active one is
emptied.

Errors: 500 "Logs konnten nicht gelöscht werden." when a log file cannot
be removed or emptied.

### `GET /api/logs/download`

Request: no body.

Response: 200 `application/x-ndjson` attachment
`pacecraft-server-logs.jsonl`: every entry of the rotated and the active
log file, oldest first, one redacted JSON object per line.

Errors: none beyond the common ones.

### `POST /api/metric-export/automatic`

Request: JSON body `{"confirmed": true, "enabled": boolean, "source":
"garmin", "provider": "intervals"}`, all four required. Optional `fields`:
non-empty list of export field keys (`weight`, `body_fat`, `resting_hr`,
`threshold_pace`, `threshold_hr`, `max_hr`, `ftp`, `run_ftp`), or `field`
with a boolean `field_enabled` to change one field against the stored
consent (not together with `fields`). Without either, enabling keeps the
stored fields or starts with `threshold_pace`, `threshold_hr` and `max_hr`;
`enabled: false` revokes every field.

Response: 200 `{"enabled", "fields", "changes"}`; `fields` lists every
export field as `{"key", "label", "enabled"}`, `changes` the entries whose
consent changed.

Errors: 400 `confirmation_required` "Der automatische Abgleich mit
Intervals.icu muss ausdrücklich bestätigt werden." when `confirmed`,
`provider`, `source` or `enabled` is missing or wrong; 400
`invalid_metric_export` "Die Auswahl der Werte ist ungültig." for an invalid
`fields`, `field` or `field_enabled`.

### `GET /api/nutrition/day`

Request: query `date` (`YYYY-MM-DD`, default today).

Response: 200 `{"ok": true, ...}` with the day of `get_day_summary`: `date`,
`total_kcal`, `total_carbs_g`, `total_protein_g`, `total_fat_g`,
`total_sugar_g`, `total_fiber_g`, `total_salt_g`, `known_macro_totals`,
`known_intake_totals`, `entries_without_macros`, `entry_count`, `entries` and
`energy_expenditure`; a
macro total is `null` unless every entry reports it. `sessions` lists the
day's sessions (`id`, `sport`, `started_at_local`, `elapsed_duration_s`); each
`pre_session`/`during_session` entry carries `session`, its attached
session or `null`. `macro_ranges` maps
`protein_g`, `carbs_g` and `fat_g` to `[low, high]` where weight and training
calendar allow it.

Errors: 400 "Ungültiges Datumsformat '{value}'. Erwartet wird YYYY-MM-DD." for
an invalid `date`.

### `POST /api/nutrition/entry`

Request: JSON body, either `components` alone or one meal. Meal fields:
`description` (cut to 500 characters; required unless `product_id` supplies it),
`kcal` (0 to 10000, or `calories`; required unless `product_id`,
`food_ingredients` or `components` supply it), optional `carbs_g`, `protein_g`,
`fat_g` (0 to 1000, or `carbs`, `carbohydrates`, `protein`, `fat`), `meal_date`
(or `date`, default today), `meal_time` (or `logged_at`; a time or an ISO
timestamp; without one `breakfast`, `lunch` and `dinner` take 09:00, 12:00
and 18:00, other types today the current time, else no known time),
`logged_time_known` (boolean; `false` needs `meal_type`),
`estimate_uncertain` (boolean, default false: the amounts were estimated),
`meal_type` (`breakfast`, `lunch`, `dinner`, `snack`, `pre_session`,
`during_session`; default derived from the time, never a session slot),
`volume_ml` (drink volume above 0 up to 10000, absent when not stated),
`session_id` (only for a session slot: a session of that day, else the
server attaches the one session or the unique match by time and leaves
the entry unattached when it is ambiguous),`source` (`manual`, `voice`, `photo`, `coach`; anything else is
`manual`), `packaging_label` (`true` marks label values), `food_ingredients`
(list of `{food_id, amount, unit}`) or `product_id` with `amount` and `unit`
(nutrients calculated from the saved product). `components` is a list of 1 to 20
items `{kind, amount, unit}` plus `product_id` (`local_product`), `food_id`
(`database`) or `name`, `kcal`, `carbs_g`, `protein_g`, `fat_g` (`manual`,
`estimate`, `packaging_label`); `unit` is `g`, `ml` or `portion`. It excludes
`product_id`, `food_ingredients`, `nutrition_basis` and every nutrient field.

Response: 200 `{"ok": true, "entry", "change"}`; `entry` is the stored entry
(`id`, `meal_date`, `logged_at`, `meal_type`, `description`, `kcal`, the macros,
`source`, `nutrition_basis`, `sync_state`, `logged_time_known`,
`estimate_uncertain`), `change` the
undo reference. A repeated `Idempotency-Key` header (UUID) answers the stored
result and writes nothing; the same key on another path answers 409.

Errors: 400 "Beschreibung der Mahlzeit ist erforderlich."; 400 "Kalorienangabe
(kcal) ist erforderlich."; 400 "Kalorien müssen zwischen 0 und 10000 liegen.";
400 "Ungültiges Datumsformat '{value}'. Erwartet wird YYYY-MM-DD."; 400
"Ungültige Uhrzeit '{value}'."; 400 "Bei unbekannter Uhrzeit ist der Mahlzeittyp
erforderlich."; 400 "Ungültiger Mahlzeittyp '{value}'. Erlaubt sind: breakfast,
lunch, dinner, snack, pre_session, during_session."; 400 "Volumen muss größer als 0
sein."; 400 `session_not_found` "Einheit nicht gefunden."; 400 "Komponenten dürfen nicht mit Einzelzutaten,
Summenwerten oder clientseitiger Herkunft kombiniert werden."; 400 "1 bis 20
Mahlzeitenkomponenten sind erforderlich."; 400 "Ungültige Mahlzeitenkomponente."
and 400 "Einheit muss g, ml oder portion sein." for a malformed component; 404
`nutrition_product_not_found` "Produkt nicht gefunden." and 409
`nutrition_product_archived` "Archivierte Produkte können nicht erfasst werden."
for an unknown or archived product; 400 `food_unit_mismatch` when `unit` differs
from the basis unit of the product; 400 `food_energy_missing` for a component
without calorie value.

### `POST /api/nutrition/entry/add-product`

Request: JSON body `{"id": string, "product_id": string, "amount": number,
"unit": string}`; `id` is the entry id, `amount` is above 0 up to 10000, `unit`
must be the basis unit of the product (`g`, `ml` or `portion`). The entry
becomes a composite of at most 20 components and its description gains " +
{product name}".

Response: 200 `{"ok": true, "entry", "change"}` with the updated entry and the
undo reference.

Errors: 400 "Ungültige Eintrags-ID." for a missing `id`; 404 "Ernährungseintrag
nicht gefunden."; 404 `nutrition_product_not_found` "Produkt nicht gefunden.";
409 `nutrition_product_archived` "Archivierte Produkte können nicht erfasst
werden."; 400 "Komponentenreferenz muss eine Zeichenkette sein." for a missing
`product_id`; 400 "Ungültige Komponentenmenge." or 400 "Komponentenmenge muss
größer als 0 sein."; 400 "Einheit muss g, ml oder portion sein."; 400
`food_unit_mismatch` "Komponenteneinheit stimmt nicht mit dem Produkt überein.";
400 `food_energy_missing` "Für dieses Produkt fehlt der Kalorienwert."; 400
"Eine Mahlzeit kann höchstens 20 Komponenten enthalten."

### `GET /api/nutrition/entry/components`

Request: query `id`, the entry id.

Response: 200 `{"ok": true, "id", "revision", "components"}`; `revision` is a
fingerprint of the components that an edit must send back; each component has `index`
(its position), `kind`, `name`, `amount`, `unit`, the nutrients (`kcal`,
`carbs_g`, `protein_g`, `fat_g`, `sugar_g`, `fiber_g`, `salt_g`, unknown as
null) and `nutrition_basis` (its origin). A meal without components is one
component that keeps its values; a single product or a database meal is
split into its product or foods.

Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht gefunden."

### `POST /api/nutrition/entry/components`

Request: JSON body `{"id": string, "revision": string, "edits": [...], "meal": {...}}`;
`edits` and `meal` are each optional, one is required. `meal` changes the meal
itself: `meal_date` (YYYY-MM-DD), `meal_type` (a new type moves a default time to the type's
default), and `meal_time` (HH:MM) or `logged_time_known: false` (the time is
unknown, only the type stays); a `meal` without `edits` leaves the components and
the origin as stored. `id` is the
entry id, `revision` the one `GET /api/nutrition/entry/components` returned, and
each edit names a component by its `index` (see
`GET /api/nutrition/entry/components`) and is one of `{"index", "remove": true}`,
`{"index", "amount"}` (above 0 up to 10000, the same unit) or a swap
`{"index", "food_id"}` / `{"index", "product_id"}` with optional `amount` and
`unit` (default: the component's own, so the amount stays). An add
`{"add": {"food_id" | "product_id", "amount", "unit"}}` names no index and
appends one component, at most 20 in all. Every index at
most once, other components stay as stored. The server scales the nutrients from
the stored snapshot or calculates them from the food or product and the amount;
the client sends none. The meal becomes a composite and keeps its description;
templates and saved meals are not changed.

Response: 200 `{"ok": true, "entry", "change"}` with the updated entry and the
undo reference.

Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht gefunden.";
409 `meal_changed` "Die Mahlzeit hat sich geändert. Bitte erneut öffnen." when the
components differ from the `revision`; 400 "Ungültige Änderung der
Mahlzeitenkomponenten." for a malformed edit; 400
`last_component` when nothing would remain; 400 "Eine Mahlzeit kann höchstens 20
Komponenten enthalten."; 400 "Ungültige Komponentenmenge." or
"Komponentenmenge muss größer als 0 sein."; 404 `food_not_found`, 404
`nutrition_product_not_found`, 409 `nutrition_product_archived`, 400
`food_unit_mismatch` and 400 `food_energy_missing` for a swap or add target.

### `POST /api/nutrition/entry/delete`

Request: JSON body `{"id": string}` (or `entry_id`), the entry id.

Response: 200 `{"ok": true, "status": "ok", "deleted_id", "change"}`; `change`
is the undo reference.

Errors: 400 "id ist erforderlich zum Löschen." for a missing id; 404
"Ernährungseintrag nicht gefunden."

### `POST /api/nutrition/entry/estimate`

Request: JSON body `{"id": string, "estimate_uncertain": boolean}`.

Response: 200 `{"ok": true, "entry", "change"}` with the updated entry and the
undo reference. The logged values are never changed (#3100).

Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht gefunden.";
400 "estimate_uncertain muss true oder false sein."

### `POST /api/nutrition/entry/session`

Request: JSON body `{"id": string, "session_id": string}`; `id` is the entry id,
`session_id` an active session of the entry's day, the day before or after.

Response: 200 `{"ok": true, "entry", "change"}` with the updated entry and the
undo reference. The choice is kept: a later refresh never changes it.

Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht gefunden.";
400 `session_not_found` "Einheit nicht gefunden."; 400 "Eine Einheit kann nur bei
„Vor/Während der Einheit“ gesetzt werden." for another meal type; 400
"session_id ist erforderlich." for an empty `session_id`.

### `GET /api/nutrition/products`

Request: query `q` (search text, optional), `source`, `scope` and `barcode`,
checked in this order. `source=database` lists the stored food database entries
(at most 50, newest first without `q`). `scope=all` lists own products and
stored database foods matching `q`, each with `usage_count` (the logged meals
that used it): the best name matches of `q` first, then the most used, then by
name (#3435). A `barcode` looks the product up, local
first, then the food databases. Otherwise the active own products matching `q`,
favorites first, at most 50.

Response: 200. `source=database`: `{"ok": true, "foods"}`, each food with
`missing_fields`. `scope=all` and the plain list: `{"ok": true, "products"}`.
Barcode: `{"ok": true, "foods", "product", "local", "source"}` with `source`
`local`, `yazio` or `open_food_facts`, plus a `notice` for a database hit.

Errors: none beyond the common ones.

### `POST /api/nutrition/products`

Request: JSON body `{"confirmed": true, "product": {...}}`, or the product
fields next to `confirmed`. Product fields: `name` (required, at most 200
characters), `brand` (cut to 120), `barcode` (8, 12, 13 or 14 digits, else
dropped), `basis_amount` (above 0 up to 10000) and `basis_unit` (`g`, `ml`,
`portion`), both required, `kcal`, `carbs_g`, `protein_g`, `fat_g`, `sugar_g`,
`fiber_g`, `salt_g` (0 to 10000, empty is unknown), `confidence` (clamped to 0
to 1), `source` (`packaging_label` default, `manual`, `open_food_facts`,
`yazio`, `bls`, `fddb_export`), `source_url` (cut to 500), `external_id` (cut to
200), `id` (saves over that product) and `status` (`active` or `archived`).
Saving a new product with a barcode fills its empty fields from the stored
database foods of that barcode.

Response: 200 `{"ok": true, "product", "change"}` with the stored product and
the undo reference.

Errors: 400 `confirmation_required` "Das Produkt muss ausdrücklich bestätigt
werden."; 400 `invalid_food_extraction` "Ein Produktname ist erforderlich.",
"Ungültiger Wert für {field}.", "Ungültige Bezugsmenge.", "Bezugsmenge muss
zwischen 0 und 10000 liegen." or "Bezugsmenge und Einheit sind erforderlich.";
400 "Ungültige Produktquelle."; 409 `nutrition_product_barcode_conflict` "Diese
EAN ist bereits einem lokalen Produkt zugeordnet."

### `PUT /api/nutrition/products`

Request: JSON body `{"id": string, "confirmed": true, ...}` with the fields to
change, as for the product save; they are merged into the stored product. For a
stored database food only the nutrient values (`kcal`, `carbs_g`, `protein_g`,
`fat_g`, `sugar_g`, `fiber_g`, `salt_g`) and the sizes (`portion_amount`,
`portion_unit`, `package_amount`, `package_unit`) can change; a changed size is
the athlete's own and wins over the database's.

Response: 200 `{"ok": true, "product", "change"}` with the updated product and
the undo reference.

Errors: 400 `confirmation_required` "Das Produkt muss ausdrücklich bestätigt
werden."; 400 "id ist erforderlich zum Aktualisieren."; 404
`nutrition_product_not_found` "Produkt nicht gefunden."; 404 `food_not_found`
"Datenbankeintrag nicht gefunden."; 400 `food_database_field_fixed` "Bei einem
Datenbankeintrag sind nur Nährwerte, Portion und Packung änderbar."; the validation errors of the
product save.

### `POST /api/nutrition/products/archive`

Request: JSON body `{"id": string, "confirmed": true}`.

Response: 200 `{"ok": true, "product", "change"}` with the archived product and
the undo reference.

Errors: 400 `confirmation_required` "Das Archivieren muss ausdrücklich bestätigt
werden."; 404 `nutrition_product_not_found` "Produkt nicht gefunden."

### `GET /api/nutrition/products/cleanup`

Request: query `days`, one of 30, 90, 180 or 365.

Response: 200 `{"days", "count", "products"}`, each product `id`, `name`,
`brand`, `last_used` (newest meal day or null) and `created_at`; newest
use first. Favorites and products a saved meal or template uses are
never listed.

Errors: 400 `invalid_days` "Bitte 30, 90, 180 oder 365 Tage wählen.".

### `POST /api/nutrition/products/cleanup`

Request: JSON body `{"days": 30 | 90 | 180 | 365, "confirmed": true}`. The
server finds the products itself, as the preview does: own products are
archived, stored database foods removed.

Response: 200 `{"ok": true, "count", "change"}`; `change` undoes the whole
run through `POST /api/change-history/undo` (null when nothing was removed).

Errors: 400 `confirmation_required` "Das Aufräumen muss ausdrücklich
bestätigt werden."; 400 `invalid_days` "Bitte 30, 90, 180 oder 365 Tage
wählen.".

### `POST /api/nutrition/products/database/delete`

Request: JSON body `{"id": string, "confirmed": true}`.

Response: 200 `{"ok": true, "id", "status": "removed"}`.

Errors: 400 `confirmation_required` "Das Entfernen muss ausdrücklich bestätigt
werden."; 404 `food_not_found` "Datenbankeintrag nicht gefunden."

### `POST /api/nutrition/products/database/refresh`

Request: JSON body `{"id": string}`, an own product id or a stored database food
id (`off:...` or `yazio:...`). Only empty fields are filled; known values stay.

Response: 200 for an own product: `{"ok": true, "product", "notice", "change"}`
(`change` only when fields were filled); for a database food: `{"ok": true,
"food"}` with `missing_fields` and a `notice` when a source was skipped.

Errors: 409 `nutrition_product_archived` "Archivierte Produkte werden nicht
aktualisiert."; 400 `nutrition_product_barcode_missing` "Zum Aktualisieren
braucht das Produkt eine EAN. Trage sie beim Bearbeiten ein."; 404
`food_not_found` "Datenbankeintrag nicht gefunden."; 409 `not_configured` "Yazio
ist nicht eingerichtet." for a Yazio food without credentials; 502
`food_database_unavailable` "Der Datenbankeintrag konnte nicht aktualisiert
werden."

### `POST /api/nutrition/products/extract`

Request: JSON body `{"image_data_url": string}`, a `data:image/jpeg`,
`image/png` or `image/webp` base64 URL of at most 5 MiB decoded. Without
`image_data_url` the body is validated as an extraction (`name`, `brand`,
`barcode`, `basis_amount`, `basis_unit`, `kcal`, `carbs_g`, `protein_g`,
`fat_g`, `sugar_g`, `fiber_g`, `salt_g`, `confidence`; `name` required). The
body limit is 7 056 044 bytes.

Response: 200 `{"ok": true, "candidate", "extraction", "provenance":
"packaging_label", "requires_confirmation": true}`; `extraction` repeats
`candidate`. Nothing is saved.

Errors: 413 `food_image_too_large` "Das Verpackungsfoto ist zu groß."; 415
`food_image_type` "Nur JPEG-, PNG- oder WebP-Fotos werden unterstützt." or
"Dateityp und Bildinhalt stimmen nicht überein."; 400 `invalid_food_image` "Das
Verpackungsfoto ist ungültig."; 503 `provider_unavailable` "Fotoerkennung ist
nicht verfügbar." or "Der OpenAI-Dienst ist nicht verfügbar."; 502
`invalid_provider_response` "Die Nährwerttabelle konnte nicht gelesen werden.";
400 `invalid_food_extraction` for an invalid candidate (as for the product
save).

### `POST /api/nutrition/products/favorite`

Request: JSON body `{"id": string, "favorite": boolean}`.

Response: 200 `{"ok": true, "product"}` with the updated product.

Errors: 400 "favorite muss true oder false sein."; 404
`nutrition_product_not_found` "Produkt nicht gefunden."

### `POST /api/nutrition/products/lookup`

Request: JSON body `{"barcode": string}` or `{"query": string}` (alias `q`, at
least 2 characters), with the optional `source` `open_food_facts`, `yazio` or
`bls` for a name search. Without a local hit the food databases are asked.

Response: 200 `{"ok": true, "foods", "product", "local", "source", "notice"}`;
`product` is the first hit or `null`; a local hit has `local: true` and `source:
"local"`; `notice` comes with a database hit.

Errors: 400 "Suchbegriff muss mindestens 2 Zeichen enthalten." without a barcode
and a query of fewer than 2 characters; 400 "Suchbegriff muss 2 bis 120 Zeichen
enthalten." for a longer query; 400 "Ungültige Lebensmitteldatenbank." for
another `source`.

### `GET /api/nutrition/products/refresh-all`

Request: no query, no body.

Response: 200 `{"running": bool}`, after a start also `total`, `done`,
`filled`, `unchanged`, `skipped` (own products without an EAN),
`failed`, `started_at` and, once ended, `finished_at`.

Errors: none beyond the common ones.

### `POST /api/nutrition/products/refresh-all`

Request: JSON object; its content is ignored. A run already in progress
is not started again.

Response: 200 as `GET /api/nutrition/products/refresh-all`.

Errors: none beyond the common ones.

### `POST /api/nutrition/refresh`

Request: JSON body `{"area": string, "date": "YYYY-MM-DD", "days": integer}` and
no other key. `area` is `diary`, `week`, `body` or `products`. `date` is
optional: today for `diary` and `body`, yesterday for `week`; for `week` and
`body` it must not lie in the future. `days` is `28`, `91`, `182` or `365` for `week`
(default `28`) and `14` or `84` for `body` (default `84`), and ends at `date`. `diary` refreshes the Garmin energy
expenditure of that day, `week` the Garmin daily totals, `body` the Garmin
weight; `products` only reads the local products and ignores `date` and `days`.

Response: 200 `{"ok": true, "area", ...}`. `diary`: `status`, `meal_status`
(`local`), `summary` (the day as in `GET /api/nutrition/day`) and
`expenditure_refresh`. `products`: `status` `local` and `products` (active own
products). `week` and `body`: the Garmin result, `status` (`ok` or `partial`),
`source`, `data_source`, `start`, `end`, `records`, `synced_at`, or `status`
`partial` with `reason` (`not_configured`, `not_supported`,
`library_unavailable`, `provider_unavailable`) when Garmin cannot be read.

Errors: 400 "Ungültiger Ernährungsbereich." for another `area`; 400 "Ungültiger
Anfrageinhalt." for another key; 400 "Ungültiges Datumsformat '{value}'.
Erwartet wird YYYY-MM-DD." for an invalid `date`; 400 "Der Zeitraum muss 28, 91, 182
oder 365 Tage umfassen." (`week`) or "... 14 oder 84 Tage ..." (`body`); 400 "Das Datum darf nicht in der Zukunft liegen."; 503
`provider_busy` "Garmin wird bereits aktualisiert."

### `GET /api/nutrition/session-fuelling`

Request: query `sport` (`run`, `ride`), `environment` (`indoor` and
`virtual` are indoors, anything else outdoors), `date` (YYYY-MM-DD) and `duration_s` (planned
seconds, up to 24 h); no body.

Response: 200 with `status` `not_long` (another sport or under 60 min)
or `ready` with `duration_s`, `forecast_c` (cached forecast, outdoors),
`sweat_rate` (`l_per_h`, `sessions`, `similar`, `temperature_c`; null
without own data), `drinking` (`l_per_h`, `total_l`, `max_l_per_h`,
`within_loss_share` with the expected `loss_l` when the loss stays
within 2 % of body weight, `sodium_g_per_l`, or `generic_l_per_h` without own data),
`drinking_source`, `carbohydrates`, `carbohydrate_source` and
`weight`. It reads stored data only and fetches nothing. With `session_id`
(and `date`, the day the session started) in the query instead: the
intake logged for that performed session, facts only: `session_id`,
`duration_s`, `during` (`entries`, `carbs_g`, `carbs_g_per_h`, `advised`
step, `notable` true only when the rate is more than 20 % below the
advised lower bound, `volume_ml` and `ml_per_h` with an entry without ml
counted as 0 ml, `entries_without_volume` naming how many;
unknown values are `null`, never 0), `before` (list of `carbs_g`,
`minutes_before`), `after` (list of `carbs_g`, `minutes_after`) and
`items` (the entries behind them: `side`, `description`, `carbs_g`,
`volume_ml`, before, during, then after). An
entry of any meal type counts by its time: before up to 4 hours ahead of
the start, during from start to end (both included), after up to 2 hours
past the end; one inside another session's window belongs to that one, and one after a session and before another is listed for both with `shared` true.

Errors: 400 `invalid_session_fuelling` "Ungültige Angaben für die
Verpflegungsempfehlung." for a missing or invalid query value; 404
`session_not_found` "Einheit nicht gefunden." for an unknown, hidden or
deleted `session_id`.

### `GET /api/nutrition/templates`

Request: no query, no body.

Response: 200 `{"templates"}`; each template has `id`, `name`,
`description`, `meal_type`, `kcal`, `carbs_g`, `protein_g`, `fat_g`,
`source`, `nutrition_basis` and `updated_at`.

Errors: none beyond the common ones.

### `POST /api/nutrition/templates`

Request: JSON body of the Coach tool `save_nutrition_template`: `name` (1 to 120
characters, unique), optional `id` (changes that saved meal), `description`,
`meal_type` and either `components` (1 to 20 items as in `POST
/api/nutrition/entry`, calculated by the server) or `food_ingredients`, or
the values `kcal`, `carbs_g`, `protein_g`, `fat_g`. A saved meal never
changes diary entries already logged.

Response: 200 `{"ok": true, "template", "change"}`; `change` is the undo
reference of the saved meal.

Errors: 400 "Mahlzeitname muss 1 bis 120 Zeichen enthalten."; 409 "Dieser
Mahlzeitname ist bereits vergeben. Lies die Vorlage und ändere sie
gezielt."; 400 "Maximal 200 gespeicherte Mahlzeiten sind möglich."; 404
"Gespeicherte Mahlzeit nicht gefunden." for an unknown `id`; the component
errors of `POST /api/nutrition/entry`.

### `POST /api/nutrition/templates/delete`

Request: JSON body `{"id": string, "confirmed": true}`.

Response: 200 `{"ok": true, "deleted_id", "change"}`.

Errors: 409 "Das Löschen muss bestätigt werden." without `confirmed: true`;
404 "Gespeicherte Mahlzeit nicht gefunden.".

### `POST /api/nutrition/templates/from-entry`

Request: JSON body `{"id": string, "name": string}`; `id` is the diary
entry, `name` the saved meal's name (1 to 120 characters, unique). The
entry's values and basis are copied as stored for one portion; a meal in a
session slot becomes a snack.

Response: 200 `{"ok": true, "template", "change"}`.

Errors: 404 "Ernährungseintrag nicht gefunden." for an unknown entry; the
name errors of `POST /api/nutrition/templates`.

### `POST /api/nutrition/templates/log`

Request: JSON body `{"id": string, "portions": number, "meal_date": string,
"meal_time": string, "meal_type": string, "volume_ml": number}`; `portions`
is above 0 up to 20 (default 1), the other fields are optional and as in
`POST /api/nutrition/entry`. The values are the saved meal's, scaled by the
server.

Response: 200 `{"ok": true, "entry", "change"}`.

Errors: 404 "Gespeicherte Mahlzeit nicht gefunden."; 400 "Ungültige
Portionsanzahl." or "Portionsanzahl muss größer als 0 und höchstens 20
sein."; the date, time and type errors of `POST /api/nutrition/entry`.

### `GET /api/nutrition/week`

Request: query `days` (integer, default `7`; `7`, `28`, `91`, `182` or `365`).

Response: 200 `{"ok": true, "start_date", "end_date", "days", "averages",
"balance_kcal", "balance_days", "expenditure_source"}`. Each item of `days`
has `date`, `intake_kcal`, `expenditure_kcal` (the day's "Aus deinen Daten"
total, `expenditure_source` "own", #3600), `balance_kcal`,
`energy_expenditure` (the wearable's day), the macro totals and the intake
fields; unknown values are `null`. `averages` gives `{"value", "days"}` per
field.

Errors: 400 "Ungültiger Zeitraum." for a non-integer `days`; 400 "Zeitraum muss
7, 28, 91, 182 oder 365 Tage umfassen." for another number.

### `POST /api/nutrition/yazio/check`

Request: JSON object; its content is ignored.

Response: 200 `{"status", "checked_at"}`: `not_configured` (`checked_at` `null`)
without Yazio credentials, else `success`, `auth_failed`, `rate_limited` or
`unavailable` with the check time.

Errors: none beyond the common ones.

### `GET /api/nutrition/yazio/status`

Request: no body.

Response: 200 `{"status", "checked_at"}`. `status` is `not_configured`
(`checked_at` `null`), `unchecked` before the first check, else the result of
the last check (`success`, `auth_failed`, `rate_limited`, `unavailable`) with
its `checked_at`.

Errors: none beyond the common ones.

### `GET /api/performance`

Request: no query, no body.

Response: 200 with `performance` (the current performance context, with
`history` (with `first_thresholds`, the LT1 chart history) and
`training_focus_periods` added; built by
`PublicPerformanceStateService.performance_state`) and `garmin` (the public
Garmin projection).

Errors: none beyond the common ones.

### `GET /api/plan`

Request: query `local` (`1` skips the weather refresh and answers from
stored data; any other value or none first refreshes the weather when it is stale).

Response: 200 with `plans`, `planned`, `training_calendar`, `calendar`,
`planning_view`, `planning_compliance`, `parallel_cycling`, `weather`,
`external_calendar`, `daily_planning_context`, `planning` and
`coach_quick_actions`, composed by `PublicPlanStateService.read_public`
from one database snapshot.

Errors: none beyond the common ones.

### `GET /api/plan/checks`

Request: no parameters.

Response: 200 `{"findings": [{"code", "blocking", "dates", "message",
"evidence_strength", "evidence"}, ...]}`, shaped like the `plan_check_notes`
of a planning write; the calendar shows them per week (#4404 G5).

Errors: none beyond the common ones.

### `GET /api/planned-units/{id}/blocked-days`

Request: path `{id}`, the local unit id; query `dates`, up to 31 days as
`YYYY-MM-DD` separated by commas.

Response: 200 `{"blocked": {"YYYY-MM-DD": [name, ...]}}`: per day the names of
the calendar entries in the way (an appointment with a marker, an overlapping
entry, a competition); days that are free, past or the unit's own are left out.

Errors: 400 "Ungültige lokale Planungs-ID." for an id that is no UUID; 404
"Einheit nicht gefunden." or "Lokale Planung nicht gefunden." for an unknown,
archived or deleted unit.

### `POST /api/planned-units/{id}/date`

Request: path `{id}`, the local unit id; JSON body `{"date": "YYYY-MM-DD",
"expected_payload_hash": string}`. The date is today or later in the
athlete's time zone; the start time keeps its time of day. The hash is the
unit's content hash from the read the move was made on.

Response: 200 `{"status": "local", "local_id", "library_entry", "change"}`
with the moved unit and the undo reference (`change` is missing when the
date did not change; the unit is then left as it is). A unit already sent
to a provider shows its pending sync; nothing is written remotely.

Errors: 400 "Ungültige lokale Planungs-ID." for an id that is no UUID; 404
"Einheit nicht gefunden." for an unknown, archived or deleted unit; 409
`planning_revision_conflict` "Die Einheit wurde inzwischen geändert." for a
missing or outdated `expected_payload_hash`; 400 "Das Planungsdatum muss das
Format JJJJ-MM-TT haben."; 400 "Eine Einheit in der Vergangenheit wird nicht
geplant." for a day before today; 409 `plan_date_conflict` when an external
calendar marker rules out the day; 409 "Die lokale Einheit kann wegen „…“ nicht
verschoben werden." (or "… wegen einer bestehenden Kalendereinheit …" when
no entry has a name) for an overlapping calendar entry, with the reason
`calendar_event_open` when one of them is an appointment that still waits for
its classification.

### `POST /api/planned-units/{id}/delete`

Request: path `{id}`, the local unit id; JSON body `{"confirmed": true,
"expected_payload_hash": string}`. The hash is the unit's content hash
from the read the athlete confirmed on. The delete is the Coach's local
delete: the unit stays as a tracked tombstone, and copies at
Intervals.icu or Garmin are removed only by the athlete's next explicit
sync. It runs as one Coach change batch, so the plan bounds and the
planning revision follow as for a Coach delete.

Response: 200 `{"status": "deleted", "local_id", "change"}`; `change` is
the undo reference.

Errors: 409 `confirmation_required` "Das Löschen muss bestätigt werden."
unless `confirmed` is `true`; 409 `planning_revision_conflict` "Die Einheit
wurde inzwischen geändert." without `expected_payload_hash`; 409
`payload_hash_conflict` "Eine Planänderung ist inzwischen veraltet." for an
outdated hash or an id that names no unit (also a malformed one).

### `POST /api/planned-units/{id}/focus`

Request: path `{id}`, the local unit UUID; JSON body `{"session_focus":
string|null, "strength_intensity": string|null}`. Both fields are always
applied: an omitted or `null` field is cleared. `session_focus` must be a
focus of the unit's sport; `strength_intensity` is `light`, `moderate` or
`heavy` and only for strength units. A present `key_session` (`true`,
`false` or `null` for the app's own rule, run and ride only, #4580) is
applied too; an omitted one keeps the stored override.

Response: 200 `{"status": "local", "local_id", "library_entry"}` with the
updated unit. A focus-only change keeps the Intervals.icu sync state.

Errors: 400 "Ungültige lokale Planungs-ID." for an id that is no UUID; 404
"Lokale Planung nicht gefunden."; 403 "Nur lokale geplante Einheiten können
bearbeitet werden." for a record without a date; 400 `invalid_session_focus`
"Ungültige Art der Einheit für diese Sportart." or "Ungültige
Krafteinheit-Intensität."; 409 `plan_date_conflict` when an external
calendar marker rules out the unit's day.

### `POST /api/planned-units/{id}/garmin-exercise`

Request: path `{id}`, the local unit id; JSON body `{"exercise_index":
integer, "garmin_exercise": string, "expected_payload_hash": string}`. The
index counts into the unit's strength structure from 0; the hash is the
unit's content hash from the read the pick was made on. A name is trimmed,
cut to 80 characters and checked against the Garmin catalogue; the pair is
derived from it. An empty name removes the pick.

Response: 200 `{"status": "local", "local_id", "library_entry"}` with the
updated unit. The unit's Intervals.icu sync state is kept and nothing is
written remotely.

Errors: 404 "Einheit nicht gefunden." for an unknown or deleted unit; 409
`planning_revision_conflict` "Die Einheit wurde inzwischen geändert." for a
missing or outdated `expected_payload_hash`; 400 `invalid_exercise_index`
"Unbekannte Übung." when the unit has no strength structure or the index is
not an integer within it; 400 `invalid_strength_structure` "Unbekannte
Garmin-Übung: ..." with suggestions for a name the catalogue does not know.

### `POST /api/planned-units/{id}/update`

Request: path `{id}`; JSON body with the fields of the create route (a
missing field keeps its stored value; `key_session` true or false makes a
run or ride a key session or not, null leaves it to the app's rule and
reaches no provider, #4580), `expected_payload_hash` (the unit's
hash from the read the form came from) and `accept_plan_findings`.

Response: 200 `{"status": "local", "local_id", "plan_check_notes",
"change"}`. The unit's provider copies are replaced by the next sync.

Errors: as the create route; 409 `planning_revision_conflict` for a
missing hash; 409 `payload_hash_conflict` for an outdated hash or an
unknown id.

### `POST /api/planning/replan/apply`

Request: JSON body `{"adjustment_id": string, "confirmed": true,
"accept_plan_findings": [string], "sync_illness_to_intervals": boolean}`
(the codes of blocking plan checks the athlete accepts, `illness_hard`).
During an illness pause applying also records today's check-in as ill;
the Intervals.icu entries of the pause days are written only with
`sync_illness_to_intervals: true` (default false), once the local apply
committed, so a failed write keeps the apply.

Response: 200 `{"status", "id", "updated", "updated_checkins", "stale",
"illness_pause", "intervals_sync", "planning", "plan_check_notes",
"changes"}`; `intervals_sync` is null without the sync, else
`{"status": "ok", "synced": days}` or `{"status": "error", "error"}`;
`changes` is one undo batch for `POST /api/change-history/undo-batch`.

Errors: 409 `confirmation_required` without `confirmed: true`; 409
`preview_outdated` when a newer preview replaced it; 409 `illness_hard` for
a hard or long unit within days of a reported illness; 400 for an id that
is no UUID or a `sync_illness_to_intervals` that is no boolean; 404
"Plananpassung nicht gefunden.".

### `POST /api/planning/replan/preview`

Request: no body. The preview reads today's check-in, weather and calendar.

Response: 200 `{"id", "status": "preview", "changes", "illness_pause",
"illness_return", "message", ...}`, the stored preview the calendar's
"Plananpassung" card then shows.

Errors: 409 when more than 500 future local units exist, so the preview
cannot be built completely (the message asks to archive unneeded units).

### `GET /api/privacy/backup`

Request: no body.

Response: 200 `application/octet-stream` attachment
`pacecraft-database.backup`, a consistent snapshot of the database file
that `POST /api/privacy/restore` accepts.

Errors: 503 "Der Backup-Speicher ist nicht verfügbar." or "Die Datenbank
konnte nicht konsistent als Backup vorbereitet werden."; 413 "Das
Datenbank-Backup überschreitet das Größenlimit."; 507 "Für den
Backup-Download ist nicht ausreichend freier Speicher verfügbar."

### `POST /api/privacy/delete`

Request: JSON body `{"confirm": "LOKALE DATEN LÖSCHEN"}`, required and
compared exactly.

Response: 200 with `status` (`"ok"`), `local_data_deleted` (`true`),
`deleted_categories` (record count per category, as in the preview),
`recovery_copies_failed`, `automatic_backups_failed` and `log_files_failed` (what could not be
erased), `remote_delete_attempted` and `remote_conversation_deleted`
(the OpenAI conversation), `wahoo_revoke_attempted`, `wahoo_revoked` and
`remote_untouched`. The deletion runs under the maintenance gate and also
ends every session.

Errors: 400 "Zum Löschen muss LOKALE DATEN LÖSCHEN bestätigt werden."; 409
"Eine Datenbankwiederherstellung läuft bereits." while another restore or
deletion runs; 409 `maintenance_drain_timeout` "Laufende Aufgaben, etwa
eine Coach-Antwort, werden noch beendet. Es wurde nichts geändert. Bitte
gleich erneut versuchen."

### `GET /api/privacy/delete/preview`

Request: no body.

Response: 200 with `status` (`"preview"`), `confirmation_text` (the text
`POST /api/privacy/delete` requires), `categories` (list of `id`, `label`
and `records`, including the recovery copies and the server log files),
`remote_untouched` (list of statements about data at providers that stays
unchanged) and `openai_conversation` (statement about the OpenAI
conversation).

Errors: none beyond the common ones.

### `GET /api/privacy/export`

Request: no body.

Response: 200 `application/zip` attachment `pacecraft-export.zip`, built
from one database snapshot: `profile.json`, `application_state.json`,
`provider_settings.json`, `planning.json`, `garmin_snapshot.json`,
`weather_cache.json`, one `.jsonl` file per exported table and
`manifest.json`.

Errors: 503 "Der Export-Speicher ist nicht verfügbar."; 507 "Für den
Export ist nicht ausreichend freier Speicher verfügbar."; 408 "Der Export
überschreitet das Zeitlimit."; 413 "Der Export überschreitet das
Größenlimit."

### `GET /api/privacy/gps`

Request: no body.

Response: 200 with `enabled` (whether new GPS tracks are stored),
`stored_tracks` (number of activities holding a track) and
`confirmation_text` (`GPS-SPUREN LÖSCHEN`, required by
`POST /api/privacy/gps/delete`).

Errors: none beyond the common ones.

### `POST /api/privacy/gps`

Request: JSON body `{"enabled": boolean}`, required. Tracks already stored
stay.

Response: 200 with `status` (`"ok"`), `enabled`, `stored_tracks` and
`confirmation_text`, as in `GET /api/privacy/gps`.

Errors: 400 "enabled muss true oder false sein." when `enabled` is not a
boolean.

### `POST /api/privacy/gps/delete`

Request: JSON body `{"confirm": "GPS-SPUREN LÖSCHEN"}`, required and
compared exactly.

Response: 200 with `status` (`"ok"`), `deleted_tracks` (number deleted),
`enabled`, `stored_tracks` and `confirmation_text`. The deletion runs
under the maintenance gate.

Errors: 400 "Zum Löschen muss GPS-SPUREN LÖSCHEN bestätigt werden."; 409
"Eine Datenbankwiederherstellung läuft bereits." while another restore or
deletion runs; 409 `maintenance_drain_timeout` as for
`POST /api/privacy/delete`.

### `POST /api/privacy/restore`

Request: the raw bytes of a backup from `GET /api/privacy/backup` as the
body (no JSON), streamed to a staging file; 1 000 000 000 bytes at most.
Runs outside the maintenance gate and takes it for validation and swap.

Response: 200 with `status` (`"ok"`), `restored` (`true`) and
`previous_database_backup` (file name of the pre-restore copy of the live
database, or null); `Set-Cookie` clears the `ic_session` and `ic_csrf`
cookies, since the restored sessions are deleted.

Errors: an empty or oversized upload gets the common 400 or 413 "Ungültige
Größe des Anfrageinhalts."; 400 "Das
Datenbank-Backup konnte nicht validiert werden: ..." (redacted detail of
at most 300 characters), "Das Backup entspricht keinem unterstützten
Datenbankschema.", "Das Backup entspricht nicht exakt dem aktuellen
Datenbankschema.", "Das Backup enthält ungültige Fremdschlüssel." or
"Die Integritätsprüfung des Backups ist fehlgeschlagen."; 400 for a
schema older than 26 ("Das Backup stammt aus einem Release vor 2.0.5
..."); 503 "SQLCipher ist für die Wiederherstellung nicht verfügbar.";
507 `restore_storage_full`; 500 `restore_storage_failed`; 500
`restored_resume_failed` when the restore succeeded but the background
work could not resume; 409 "Eine Datenbankwiederherstellung läuft
bereits."; 409 `maintenance_drain_timeout`, nothing changed.

### `GET /api/profile`

Request: no query, no body.

Response: 200 with `profile` (every profile field as a string),
`competitions` (up to 100; a past competition carries `result` when a
session is linked to it) and `first_threshold_estimate`: `percent_lthr`,
`bpm`, `sessions`, `quality`, `from`, `to`, `spread_pct`, `source`, or null
without an estimate or when computing it fails. `lt2_estimates` (#3273)
holds per sport (`run`, `ride`) the local LT2 estimates `dfa_alpha1` and
`critical_speed` (run) or `critical_power` (ride): `status` `ok` with the
value (`heart_rate_bpm` and `pace_seconds_per_km`, or
`pace_seconds_per_km`, or `power_w`), `quality`, its basis and `source`, or
`unknown` with `reason`; null when computing them fails.
`threshold_offers` (#4135) lists the open offers of a new LT1 or LT2, each
with `key`, `threshold` (`lt1`, `lt2`), `sport`, `metric` (`heart_rate`,
`pace`, `power`), `source` (`dfa_alpha1`, `critical_speed`,
`critical_power`, `garmin`), `value` and `unit` (bpm, s/km, W), `current`
(the value in effect, null when none), `sessions`, `window_days`,
`quality`, `spread_pct` and `newest` (the newest session's or Garmin
value's day; each null when the source has none) and `adopt`, the exact
request body: for `lt1` `{"percent_lthr"}` of `POST
/api/profile/first-threshold/adopt`, for `lt2` `{"sport", "source",
"value", "shown"}` of `POST /api/zones/lt2/adopt`; null when computing
them fails.

Errors: none beyond the common ones.

### `PUT /api/profile`

Request: JSON object of profile fields; fields not sent keep their value,
unknown keys are ignored, `null` clears a field, values are trimmed to 4000
characters. Fields: `name`, `goals`, `sports`, `training_background`,
`typical_weekly_volume`, `availability`, `constraints`, `equipment`,
`training_preferences` and its `_running`, `_cycling`, `_swimming`,
`_strength`, `_mobility` variants, `training_model` (`pyramidal`,
`polarized`, `threshold`, `sweet_spot`), `performance_notes`, `height_cm`
(50 to 250), `sex`
(`male`, `female` or empty), `birth_year` (a whole year, 1920 to 2010),
`coaching_style`, `timezone` (IANA name), `weather_location`,
`sleep_target_hours` (4 to 12), `fueling_tolerance`, `energy_goal`
(`lose`, `hold`, `build` or empty) with `energy_goal_kcal` (whole kcal per
day, 0 to 1500, required for `lose` and `build`, empty for `hold`),
`learned_everyday_checked` (`YYYY-MM-DD` the athlete took the learned
everyday term over, or empty; the Coach cannot set it, #3577),
`first_threshold_hr` (bpm, 60 to 220, #3915) with `first_threshold_origin`
(`measured`, `estimated` or empty): a change is the run LT1 valid from
today (#4522), earlier days keep theirs, a changed value without an origin
is `measured` and an empty one clears it from today; and
`preferred_source_thresholds`,
`_body`, `_hrv`, `_resting_hr`, `_sleep` (`garmin` or empty). `weight_kg` and
`body_fat_pct` are no profile fields (#3640): Körper enters them
(`/api/body/weight`, `/api/body/body-fat`, skinfolds); a sent value is
ignored and the stored one stays as data. `thresholds` (#4524), beside
the fields: `{"run": {"lt1_hr", "lt2_hr", "lt2_pace"}, "ride":
{"lt1_hr", "lt2_hr", "ftp"}}`, each optional (bpm, s/km, W; a null
`lt1_hr` clears the LT1), saved in the same transaction as valid from
today: LT1 in the dated store, LT2 values as local zone configurations.
A new LT2 HR rescales the heart-rate zones (and an own indoor set) only
where they are the athlete's own percent of the threshold or none;
Garmin's or bpm zones stay with a preview.

Response: 200 with the saved profile (every field as a string; the LT1
fields show today's run LT1), plus `first_threshold_hint` when a stored
LT1 lies outside 75 to 95 % of the threshold HR, and with `thresholds`
a `threshold_receipt` object: `changes` (the thresholds' undo batch for
`POST /api/change-history/undo-batch`, apart from the profile's own
change), `text`, `hints` (strings) and `previews` (each `sport`,
`environment`, `expected_after_hash`, `text`) for
`POST /api/thresholds/zones`.

Errors: 400 "Die Zeitzone muss eine gültige IANA-Zeitzone sein."; 400
"Unbekanntes Trainingsmodell; erlaubt: pyramidal, polarized, threshold,
sweet_spot"; 400 "Unbekannte bevorzugte Quelle; erlaubt: garmin oder leer.";
400 "Unbekanntes Geschlecht; erlaubt: male, female oder leer."; 400 "Das
Geburtsjahr muss zwischen 1920 und 2010 liegen."; 400 "Die Größe muss
zwischen 50 und 250 cm liegen.", "Das Schlafziel muss zwischen 4 und 12
Stunden liegen."; 400
"Die Herkunft der ersten Schwelle muss gemessen oder geschätzt sein."; 400
"Die gemessene erste Schwelle muss zwischen 60 und 220 bpm liegen."; 400
"Die erste Schwelle muss unter der LSHF ({bpm} bpm) liegen."; 400 "Die
erste Schwelle muss unter der maximalen Herzfrequenz ({bpm} bpm) liegen.";
for `thresholds` also 400 "Schwellen gibt es nur für Laufen und Rad.",
"Unbekannter Schwellenwert: {field}.", "Ungültiger Schwellenwert:
{field}.", "Die LT2-Herzfrequenz muss zwischen 80 und 230 bpm
liegen.", "Die LT2-Pace muss zwischen 2:30 und 15:00 min/km liegen.",
"Die FTP muss zwischen 50 und 1000 W liegen.", "Die LSHF muss unter der
maximalen Herzfrequenz ({bpm} bpm) liegen.", "Die LSHF muss über der
ersten Schwelle ({bpm} bpm) liegen." and the zone errors of `PUT
/api/zones`. A refused threshold leaves the profile unchanged too.

### `POST /api/profile/first-threshold/adopt`

Request: JSON body `{"percent_lthr": number, "replace_measured": boolean,
"window_weeks": 6 | 8 | 12}`. `percent_lthr` is required and must equal the
current estimate from `GET /api/profile`, or with `window_weeks` the one of
that window from `GET /api/thresholds/estimates` (#4518);
`replace_measured: true` is needed to replace a value stored with origin
`measured`. Or `{"step_test": string, "heart_rate_bpm":
number, "replace_measured": boolean}` adopts the good LT1 of the run step
test with that session id (#3833) in bpm (#3915);
`heart_rate_bpm` must equal `step_test.lt1.heart_rate_bpm` of
`GET /api/activities/{id}`.

Response: 200 `{"profile": object, "first_threshold_estimate": object,
"adopted": boolean, "threshold_receipt": object}`. The estimate is stored
in bpm of today's run threshold HR with origin `estimated`, its method
and window as the run LT1 valid from today, through the threshold change
of `PUT /api/profile` (#4518); `threshold_receipt` is its receipt (see
there). `adopted` is `false` without a write and without a receipt when
that value is already in effect.

Errors: 409 "Es liegt keine Schätzung der ersten Schwelle vor."; 409 "Die
Schätzung hat sich geändert. Bitte die Anzeige aktualisieren." when
`percent_lthr` differs from the current estimate; 409 "Ein gemessener Wert
ist gespeichert. Zum Ersetzen bitte bestätigen." without
`replace_measured`; 409 "Dieser Stufentest liefert keinen guten Wert der
ersten Schwelle."; 409 "Der Wert der ersten Schwelle ist nicht
plausibel."; 409 "Ohne LSHF lässt sich der Wert nicht
speichern."; 400 "Die erste Schwelle muss unter der LSHF ({bpm} bpm)
liegen." or "... unter der maximalen Herzfrequenz ({bpm} bpm) liegen.";
404 for an unknown session.

### `GET /api/providers/connections`

Request: no body.

Response: 200 with `providers`, an object keyed by provider id (`openai`,
`anthropic`, `intervals`, `garmin`, `wahoo`, `weather`) whose values hold
`status`, `checked_at` and `guidance`. `status` is `not_configured`,
`unchecked`, `checking`, `unknown` or the result of the last check in
this process (`success`, `auth_failed`, `rate_limited`, `unavailable`,
`scope_missing`, `unsupported`, `misconfigured`, `busy`); `guidance` is
a German recovery hint only for `auth_failed`, else an empty string.

Errors: none beyond the common ones.

### `POST /api/providers/{provider}/check`

Request: path `provider` (`openai`, `anthropic`, `intervals`, `garmin`,
`wahoo` or `weather`); JSON object body, which is ignored (send `{}`).

Response: 200 with `status`, `checked_at` and `guidance` as in
`GET /api/providers/connections`. The check waits at most 45 seconds and
then answers `checking` while it finishes in the background; repeating a
check for the same credentials within 10 seconds of a `success`,
`auth_failed`, `rate_limited`, `misconfigured`, `unsupported` or
`scope_missing` result returns the stored result without a new provider
request.

Errors: 404 `unknown_provider` "Unbekannter Anbieter." for any other
provider id.

### `GET /api/push`

Request: optional query `endpoint`, the device's push endpoint.

Response: 200 `{"subscribed": bool, "types": {type: bool}}`; `subscribed`
is for `endpoint`, else whether any device is subscribed; `types` holds
every notification type, true unless switched off.

Errors: none beyond the common ones.

### `POST /api/push/key`

Request: no body. The key pair is generated once and kept in the
encrypted database; the private key never leaves it.

Response: 200 `{"public_key": string}`, the base64url public point.

Errors: none beyond the common ones.

### `POST /api/push/preferences`

Request: JSON body `{"types": {type: bool}, "endpoint"?: string}` with at
least one known type; unnamed types keep their switch.

Response: 200 as `GET /api/push` for `endpoint`.

Errors: 400 "Die Benachrichtigungsarten sind ungültig." for an unknown
type, a non-boolean value or no type.

### `POST /api/push/subscribe`

Request: JSON body of at most 8 KiB, `PushSubscription.toJSON()`:
`{"endpoint": string, "keys": {"p256dh": string, "auth": string}}`. Only
the push services of Chrome and Firefox are accepted; a repeated endpoint
replaces its earlier keys; at most 10 devices are kept.

Response: 200 as `GET /api/push` for this endpoint.

Errors: 400 "Dieser Browser wird für Push-Benachrichtigungen nicht
unterstützt." for another push service or a missing endpoint; 400 "Das
Push-Abonnement ist ungültig." for malformed keys.

### `POST /api/push/unsubscribe`

Request: JSON body `{"endpoint": string}`; without `endpoint` every
device is removed.

Response: 200 as `GET /api/push` for this endpoint.

Errors: none beyond the common ones.

### `GET /api/readiness`

Request: no body.

Response: 200 when ready, else 503, with the same body: `status`
(`"ready"` or `"not_ready"`), `ready`, `checks` (booleans `database`,
`schema`, `data_directory`, `maintenance`) and `maintenance` (`active`).

Errors: 503 with the body above while any check fails, including during
a restore.

### `POST /api/routes/rename`

Request: JSON body `{"route_id": string, "name": string}`; `name` is trimmed
and must be 1 to 60 printable characters without control characters.

Response: 200 `{"status": "ok", "route_id", "label"}` with the trimmed name
as `label`.

Errors: 400 "Der Name muss aus 1 bis 60 Zeichen ohne Steuerzeichen
bestehen." for an invalid `name`; 404 "Nicht gefunden." when `route_id`
names no stored route.

### `PUT /api/settings/automatic-turns`

Request: JSON body with any of `{"morning": bool, "sessions": bool,
"sports": {"run"|"ride"|"strength"|"other": bool}}`: the morning
check-in once the night's sleep is stored, and the analysis of each new
session of a checked sport group (running and cycling preselected). The
turns only read and propose.

Response: 200 `{"morning": bool, "sessions": bool, "sports": {...}}`,
every switch.

Errors: 400 "Unbekannte automatische Coach-Einstellung.". 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `PUT /api/settings/credentials`

Request: JSON object whose keys are credential fields and whose values are
strings (stored after trimming, at most 4096 characters, no control
characters) or `null` / a blank string (clears the value stored in the app,
so the environment value applies again). Fields: `openai_api_key`,
`anthropic_api_key`, `intervals_api_key`, `garmin_personal_api_key`,
`wahoo_client_secret`, `yazio_password`, `calendar_ical_url` (the shared
calendar's private ICS address: HTTPS, no user or password, no local host;
it takes the place of the `CALENDAR_ICAL_URL` setting), `openai_base_url`,
`anthropic_base_url` (HTTPS, or HTTP on loopback), `intervals_athlete_id`,
`wahoo_client_id`, `garmin_personal_api_key_expires` (`YYYY-MM-DD`; changing
the key without it clears the stored date), `garmin_email`, `yazio_email`.
Fields not sent keep their value; the whole submission is validated before
anything is written. Setting (not clearing) `openai_base_url`,
`anthropic_base_url`, `wahoo_client_id` or `wahoo_client_secret` also needs
`app_password`, the APP_PASSWORD entered again; it is checked in constant
time before anything is written, rate limited to 10 attempts per 15 minutes
and client address, and never stored. Saving or clearing
`garmin_personal_api_key` or `garmin_email` also resets a paused Garmin
capability.

Response: 200 with the credential status, never a secret value: `fields`
(per field `source` `db`, `env` or `none`, `configured`, and `value` for
`openai_base_url`, `anthropic_base_url`, `intervals_athlete_id`,
`wahoo_client_id` and `garmin_personal_api_key_expires` only),
`garmin_connected`, `garmin_connection_source`, `openai_configured`,
`anthropic_configured`, `intervals_configured`, `wahoo_configured`,
`yazio_configured` and `garmin_connection` (`connected`, `source`,
`mfa_pending`). `garmin_email` and `yazio_email` are reported as configured
only.

Errors: 403 "Das App-Passwort fehlt oder ist falsch. Es wurde nichts
geändert." when `app_password` is missing or wrong for a field above; 400
"Unbekanntes Zugangsdatenfeld."; 400 "Ungültiger Wert für {field}." for a
non-string value, an over-long one or one with control characters; 400
"Ungültiges Ablaufdatum."; 400 "Die Kalenderadresse muss eine HTTPS-URL ohne
Zugangsdaten sein." (also for a local host or a bad port); 400 "OPENAI_BASE_URL muss HTTPS oder HTTP auf
Loopback verwenden." (`ANTHROPIC_BASE_URL` for the other field); 409
"Der In-App-Coach ist ausgeschaltet." (`coach_off`) for an OpenAI or Anthropic field while
`IN_APP_COACH` is not on, before anything is written.

### `GET /api/settings/mcp`

Request: none.

Response: 200 `{credentials: [{id, label, scope, created_at,
last_used_at, narrowed?}], enabled, disabled_reason, push_subscribed, turns:
[{client_turn_id, started_at, changed_at, labels, undoable, undone_at,
credentials, credential_labels, full_access}], undoable_total, unlisted}`:
`credential_labels` maps each writing credential to its label when it
wrote (#4533); the newest ten MCP
turns and the newest 50 older undoable ones, with the count of all
undoable turns and of those not listed; never a token or digest.
`push_subscribed` is whether any device receives Web Push. A credential
of the former middle level (`read_write`, #4519) is listed as `read`
with `narrowed: true` and only reads.

Errors: 401 without a session.

### `POST /api/settings/mcp`

Request: JSON `{label, scope, app_password}`: label 1 to 60 characters,
scope `read` ("Lesend") or `full` ("Schreibend", #4519), and the
APP_PASSWORD entered again (checked in constant time, 10 attempts per 15
minutes and client address). `full` (#4402) also needs `confirm_full: true`
and `client_address`: one address inside `MCP_ALLOWED_NETWORKS` that is
no default gateway, trusted proxy, loopback or address of this server.

Response: 201 `{token, credential}` with `Cache-Control: no-store`; the
token is never shown again. A full credential names its
`client_address`; its token works only from that socket peer.

Errors: 403 for a missing or wrong APP_PASSWORD; 400 for the label,
scope, a missing confirmation or a refused client address; 409 when 5
credentials or one with the same label already exist (several full
credentials may, #4533); 429 when rate limited.

### `POST /api/settings/mcp/{id}/revoke`

Request: none; the path names the credential id.

Response: 200 `{status: "revoked"}`.

Errors: 404 for an unknown id.

### `PUT /api/settings/model`

Request: JSON body `{"model": string, "task": string}`. `task` is
`conversation` (default), `planning` (the quick actions) or `nutrition`
(label photo and product web search). `model` is `claude-opus`,
`claude-sonnet`, `claude-haiku`, the model configured in the environment,
or, with the default OpenAI base URL, `gpt-6-luna`, `gpt-6-sol`,
`gpt-6.1-sol` or `gpt-6-astra`.

Response: 200 `{"model": string}`.

Errors: 400 "Nicht unterstützte Modellauswahl."; 400 "Für dieses Modell
fehlt der API-Schlüssel unter Mehr › Anbindungen." when the model's provider
has no key; 400 "Unbekannte Coach-Aufgabe.". 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `PUT /api/settings/service-tier`

Request: JSON body `{"service_tier": string}`, case-insensitive: `default`,
`fast` or `ultrafast`, as far as the selected model supports it. `fast` needs
`gpt-6-luna`, `gpt-6-sol`, `gpt-6.1-sol` or `gpt-6-astra`, `ultrafast`
`gpt-6.1-sol` or `gpt-6-astra`; with a custom OpenAI base URL or any other
model only `default`.

Response: 200 `{"service_tier": string}`.

Errors: 400 "Nicht unterstützter Geschwindigkeitsmodus für dieses Modell.". 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `PUT /api/settings/thinking-level`

Request: JSON body `{"thinking_level": string, "task": string}`; the level is
case-insensitive: `low`, `medium` or `high`. `task` is
optional, as for the model.

Response: 200 `{"thinking_level": string}`.

Errors: 400 "Nicht unterstütztes Thinking Level."; 400 "Unbekannte
Coach-Aufgabe.". 409 "Der In-App-Coach ist ausgeschaltet." (`coach_off`) while `IN_APP_COACH` is not on.

### `GET /api/state/events`

Request: query `since` (last seen event id: ASCII digits, at most 19;
default 0).

Response: 200 `text/event-stream`, kept open until the client or its
session ends. It sends the retained events after `since` as SSE events
named `provider`, `job`, `planning`, `coach` or `sync` (each with `id:`
and a JSON object), then `ready` with `latest_event_id`. A `since` the
buffer no longer covers, or ahead of it (earlier process), sends `reset`
with `reason` `gap` and `latest_event_id` instead of the events, then
`ready`. Every 15 seconds
without an event it sends `heartbeat` with `latest_event_id`.

Errors: 400 `invalid_event_cursor` "Die Event-ID ist ungültig." for a
malformed `since`, before the stream starts.

### `POST /api/sync/jobs`

Request: `POST /api/sync/jobs` with JSON body `{"provider": string,
"type": string, "payload": object}`. `provider` is a registered provider
id (case-insensitive); `type` is optional (default `refresh`) and one of
`refresh`, `activity_details`, `plan_push`, `competition_push`,
`historical_backfill`, `wellness_backfill` or
`stream_backfill`, as far as the provider supports it. Without `payload`,
the top-level `days`, `force` and `reason` fields are used as the payload.
The payload fields are validated per provider and job type; a refresh
takes `days` (`-1` or 1 up to the provider's window, at most 365 for
Intervals.icu and 90 for the others), `force` (boolean), `reason` and
`end_date`.

Response: 202 with the queued job (as `GET /api/sync/jobs/{id}`),
requested by `user`.

Errors: 400 `invalid_job_request` with the validation text, for example
"Unsupported provider.", "Unsupported job type.", "Job payload must be an
object." or "Der Job enthält nicht unterstützte Felder." (nutrition is never
sent to a provider, so a `nutrition_sync` type is an unsupported job type);
409 `not_configured` with the provider's
setup message for `garmin`, `wahoo` and `intervals`.

### `GET /api/sync/jobs/{id}`

Request: path `id`, the job id (lowercase hexadecimal and `-`); no body.

Response: 200 with `id`, `provider`, `type`, `status`, `payload`,
`requested_by`, `attempts`, `progress` (`completed`, `total`),
`available_at`, `started_at`, `finished_at`, `error_class`,
`error_detail`, `items` (per item `id`, `item_key`, `operation`,
`remote_id`, `status`, `attempts`, `error_class`, `error_detail`,
`created_at`, `updated_at`), `created_at` and `updated_at`.

Errors: 404 `sync_job_not_found` "Synchronisationsjob nicht gefunden."
when no such job exists (an id with other characters matches no route).

### `GET /api/sync/status`

Request: no body.

Response: 200 with `status`, `phase`, `progress` (0 to 100),
`operation_id`, `running`, `message`, `started_at`, `finished_at`,
`last_error`, `state_versions`, `provider_freshness`, `maintenance`
(`active`, `running_operations`), `jobs` (the recent sync jobs) and
`body_push`: `garmin` (`running` and `pending` ISO days, `outcomes` per
day) and `wahoo` (`running`, `pending`, last `outcome`) of the body
value pushes.

Errors: none beyond the common ones.

### `GET /api/thresholds/estimates`

Request: query `weeks` (optional): 6, 8 (default) or 12; no body.

Response: 200 with `weeks`, `from` and `to` (the window's first and last
day) and `sports` (`run`, `ride`), each with `lt1` and `lt2`: a list of
rows `method` (`dfa_alpha1`, `step_test`, `steady_sessions`,
`critical_speed`, `critical_power`, `garmin`), `status` (`ok`, `unknown`),
`reason` (null when ok), `values` (`heart_rate_bpm`,
`pace_seconds_per_km`, `power_w`; only the known ones), `sessions`,
`from` and `to` (the sessions the value rests on, null where it has none),
`quality` (`good`, `low`, null), `spread_pct`, `in_effect` (the value in
effect comes from this method) and `adopt`, the exact request bodies: for
`lt1` `{"percent_lthr", "window_weeks"}` or `{"step_test",
"heart_rate_bpm"}` of `POST /api/profile/first-threshold/adopt`, for `lt2`
`{"sport", "source", "value", "shown", "window_weeks"}` (with
`activity_id` for a step test) of `POST /api/zones/lt2/adopt`, one per
value. Critical speed and power also carry `durations_s` (the best-effort
durations), DFA-α1 LT2 `range`. Every method reads the same window; the
step test is the last good one in it, Garmin's value its current one.
Nothing is stored.

Errors: 400 "Das Fenster muss 6, 8 oder 12 Wochen lang sein." for another
`weeks`.

### `POST /api/thresholds/zones`

Request: JSON body `{"sport": "run" | "ride", "environment": null |
"indoor", "expected_after_hash": string, "changes": object[]}` from one
entry of `threshold_receipt.previews` of `PUT /api/profile`; `changes`
is the receipt's undo batch so far. The limits are computed again on the
server: the kept ones scaled by new over old LT2 to whole bpm, the top
bound at the maximum HR; they are saved as the local configuration from
today.

Response: 200 `{"changes": object[], "text": string}`; `changes` is the
sent batch with this change, so one `POST
/api/change-history/undo-batch` undoes the thresholds and the zones.

Errors: 400 "Unbekannte Sportart oder Umgebung."; 400 "Ungültige
Änderungsliste."; 409 "Die Herzfrequenzzonen wurden inzwischen
geändert." when the zones changed since the preview.

The route exists only where the threshold change is configured.

### `POST /api/training-plans`

Request: JSON body `{"name", "goal", "start_date", "end_date", "status"}`
(dates `YYYY-MM-DD`, status one of `planned`, `active`, `paused`, `draft`,
`completed`, `archived`, `cancelled`; default `planned`) and no other field.
A unit joins the plan when it is planned with the plan's id.

Response: 200 `{"status": "created", "plan_id", "plan", "change"}`;
`change` is the undo reference.

Errors: 400 for an unknown field, a missing name, a date that is no
JJJJ-MM-TT date or a start after the end, or an invalid status.

### `GET /api/training-plans/drafts`

Request: no parameters.

Response: 200 `{"drafts": [{"id", "name", "goal", "start_date", "end_date",
"unit_count", "stale", "created_at", "plan_check_notes", "check_error"?}]}`,
newest first, at most 20. `plan_check_notes` are the findings the approval
would raise, shaped like the notes of a planning write; `check_error` names
a refusal the approval would give. A draft staged on an older plan is
`stale` and has no notes. Nothing is written.

Errors: none beyond the common ones.

### `POST /api/training-plans/drafts/{id}/approve`

Request: path `{id}`, the draft id; JSON body `{"accept_plan_findings": [...]}`
(only `illness_hard` is accepted, as a second tap) and no other field.

Response: 200 `{"ok", "status": "committed", "artifact_id", "plan_id",
"library_entry_ids", "plan_check_notes", "changes"}`; `changes` is one undo
batch of the plan and its units. An already saved draft answers
`already_applied`. Nothing is written remotely.

Errors: 404 `artifact_not_found`; 409 `artifact_not_available` for a
discarded draft; 409 `planning_revision_conflict` "Der lokale Plan wurde
inzwischen geändert." for a draft staged on an older plan; 409
`illness_hard` for a unit the health rule blocks; 409 `plan_check_failed`
or `plan_date_conflict` as the tool gives them.

### `POST /api/training-plans/drafts/{id}/discard`

Request: path `{id}`; JSON body `{}`.

Response: 200 `{"ok", "status": "discarded", "artifact_id"}`.

Errors: 404 `artifact_not_found`; 409 `artifact_not_available` for a draft
already saved or closed.

### `POST /api/training-plans/{id}/delete`

Request: path `{id}`; JSON body `{"confirmed": true}` and no other field.

Response: 200 `{"status": "deleted", "plan_id", "changes"}`; `changes` is
one undo batch of the plan and the units that named it.

Errors: 409 `confirmation_required` "Das Löschen muss bestätigt werden."
without `confirmed: true`; 400 for an id that is no UUID; 404
"Trainingsplan nicht gefunden.".

### `POST /api/training-plans/{id}/replace`

Request: path `{id}`; JSON body `{"start", "end"}` (the period, today or
later), `"replaced_ids"` (the ids of the units the athlete saw listed),
`"workouts"` (the new units with the fields of `POST /api/library`),
`"accept_plan_findings"` and `"confirmed": true`. One transaction; the
replaced units stay in the local history; nothing is written remotely.

Response: 200 `{"status": "replaced", "archived_count", "created_count",
"plan_id", "plan_check_notes", "change"}`.

Errors: 409 `confirmation_required` "Das Ersetzen muss bestätigt werden."
without `confirmed: true`; 409 `period_changed` when the period holds other
units now; 409 `plan_not_available` for an archived plan; 409
`plan_date_conflict` for a day the calendar rules out; 400 for no new unit,
a unit before today or outside the period.

### `POST /api/training-plans/{id}/update`

Request: path `{id}`; the fields of the create route (a missing field keeps
its stored value) and, for `status: "archived"`, `"confirmed": true`.

Response: 200 `{"status": "updated", "plan_id", "plan", "change"}`.

Errors: as the create route; 409 `confirmation_required` "Das Archivieren
muss bestätigt werden." for an archive without `confirmed`; 400 for an id
that is no UUID; 404 "Trainingsplan nicht gefunden.".

### `GET /api/wahoo/callback`

Request: no session; query `code` (authorization code), `state` and
`error`, each at most 2048 characters. The only accepted credential is
the single-use `state` stored on the server by `POST /api/wahoo/connect`
(valid 10 minutes, consumed by the first callback that matches or finds
it expired): the SameSite=Strict session cookies are not sent on Wahoo's
cross-site redirect. The call enters the maintenance operation gate.

Response: 302 with an empty `text/plain` body and `Location`
`/?wahoo=connected` after the code was exchanged and the tokens stored,
else `/?wahoo=error`.

Errors: none; an unknown, expired or reused `state`, a missing `code`, an
`error` parameter, a failed code exchange, an unconfigured Wahoo or a
disconnect during the exchange all redirect to `/?wahoo=error`.

### `POST /api/wahoo/connect`, `POST /api/wahoo/disconnect`

Request: JSON object body, which is ignored (send `{}`). Registered for
`/api/wahoo/connect` and `/api/wahoo/disconnect`.

Response: for `/api/wahoo/connect` 200 with `authorize_url`, the Wahoo
authorization URL carrying a new one-time `state` that replaces any
pending one. For `/api/wahoo/disconnect` 200 with `status` (`"ok"`),
`connected` (`false`), `remote_revoke_attempted` and `remote_revoked`
(the revocation at Wahoo is best effort; the local tokens are always
deleted).

Errors: for `/api/wahoo/connect`: 503 `not_configured` "Wahoo ist nicht
eingerichtet. Bitte Client-ID, Client-Secret und Weiterleitungs-URL in
den Server-Einstellungen hinterlegen."; 400 `invalid_redirect_uri` "Die
Weiterleitungs-URL muss eine vollständige HTTPS-URL ohne Zugangsdaten
sein." when the configured redirect is not an
HTTPS URL with host, without credentials or fragment. Disconnect has no
route-specific errors.

### `GET /api/weather`

Request: query `local` (`1` answers from the stored forecast without
contacting the weather provider; any other value or none refreshes it
when it is stale).

Response: 200 with `configured`, `state` (`not_configured`, `loading`,
`ready`, `stale` or `error`), `provider`, `days` and `recommendations`;
a ready or stale forecast adds `attribution`, `model`, `location`,
`fetched_at`, and a stale one `stale` and `error`. Without a configured
location it carries `message` instead; `error` and `loading` states
carry `error` or `loading` and `message`.

Errors: none beyond the common ones.

### `GET /api/zones`

Request: no query, no body.

Response: 200 with `sports` (`ride`, `run`, `swim`), `today` (athlete-local
date), `configurations` (each with `key`, `source` `local` or the provider,
`label`, `sport`, `metric`, `environment`, `valid_from`, `valid_until`,
`threshold`, `maximum`, `limits`, `percent_limits`, `percent_basis`),
`effective` (per sport, metric and environment the configuration in effect
today: `sport`, `metric`, `environment`, `key`), `defaults` (the standard
zones that apply where no configuration exists: per metric `power`,
`heart_rate` and `pace` the upper limits in percent of the threshold),
only when there is one, `threshold_warnings`, and `threshold_previews`:
the heart-rate zones a threshold change kept that still wait for
"Übernehmen" (each `sport`, `environment`, `expected_after_hash`,
`text`, as a `threshold_receipt` preview of `PUT /api/profile`, for
`POST /api/thresholds/zones`), recomputed while the kept zones are
unchanged.

Errors: none beyond the common ones.

### `PUT /api/zones`

Request: JSON body `{"sport": string, "metric": string, "environment":
string | null, "limits": number[], "percent_limits": number[],
"threshold": number, "maximum": number, "valid_from": string,
"from_beginning": boolean}`. `sport` is `ride`, `run` or `swim`; `metric`
is `heart_rate`, `power` or `pace`; `environment` is `null` or `indoor`.
Exactly one of `limits` (absolute upper zone limits in bpm, W or m/s) and
`percent_limits` (percent of the threshold) is required, each 3 to 7
numbers. `threshold` is required for `heart_rate` and `power`; `maximum` is
read for `heart_rate` only. `valid_from` (`YYYY-MM-DD`, not in the future)
defaults to today; `from_beginning: true` stores an undated base value
instead.

Response: 200 `{"configuration": object, "change": object | null}`;
`change` is the undo reference (`id`, `entity_type`, `action`,
`after_hash`); `export` "wird an Intervals.icu übertragen" when a
configuration changed whose metric the metric export is consented for.

Errors: 400 "Die Zonen sind ungültig: {reason}." with the invalid field
named in German ("Sportart", "Messgröße", "Umgebung", "Obergrenzen oder
Prozentgrenzen", "3 bis 7 {field} erforderlich", "Schwelle", "Maximum",
"LSHF fehlt", "FTP fehlt", "Gültig ab"); 400 "Die maximale Herzfrequenz darf nicht unter der
LSHF liegen."; 400 "Die Zonenobergrenzen dürfen nicht über der
maximalen Herzfrequenz liegen."; 400 "Die LSHF muss über der ersten
Schwelle ({bpm} bpm) liegen." for a run or ride threshold HR at or below
any LT1 of that sport in the span it holds (#4522); 400 "Das Datum „Gilt ab“ darf
nicht in der Zukunft liegen.".

The route exists only where zone editing is configured.

### `POST /api/zones/lt2/adopt`

Request: JSON body `{"sport": "run" | "ride", "source": "dfa_alpha1" |
"critical_speed" | "critical_power" | "step_test" | "garmin", "value": "heart_rate" |
"pace" | "power", "shown": number, "confirm_deviation": boolean,
"replace_local": boolean, "activity_id": string, "window_weeks": 6 | 8 |
12}`. `shown` is the number `GET /api/profile` showed in `lt2_estimates`
(bpm, s/km or W), or with `window_weeks` the one `GET
/api/thresholds/estimates` showed for that window (#4518); for
`step_test` (runs, #3833) it is `step_test.lt2` of `GET
/api/activities/{activity_id}`, adopted only when good, with the origin
`dfa_alpha1`. `garmin` (#4135) adopts Garmin's LT2 value as its entry in
`threshold_offers` shows it (run `heart_rate` or `pace`, ride `power` or
`heart_rate`), stored with the origin `garmin`.

Response: 200 `{"threshold_receipt": object}`, the receipt of the
threshold change of `PUT /api/profile` (#4518; see there): the value is
the LT2 from today with its `threshold_origin`, method and window; the
zones in effect follow as there; `changes` is the undo batch and is
empty when the value was already in effect.

Errors: 400 for an unknown sport, source or value, a `window_weeks` other
than 6, 8 or 12, or the threshold
change's own message (for example the LT2 not above the LT1); 409 with reason
`lt2_unknown` (no estimate), `lt2_changed` (`shown` differs from the
current estimate), `lt2_replace_local`
(a value the athlete entered is in effect; send `replace_local: true`),
`lt2_deviation` (more than 5 % from the value in effect; send
`confirm_deviation: true`).

### `PUT /api/zones/remove`

Request: JSON body `{"key": string, "confirmed": true}`; `key` is the `key`
of a local configuration from `GET /api/zones`.

Response: 200 `{"configuration": null, "change": object | null}`; `change`
is the undo reference (`id`, `entity_type`, `action`, `after_hash`).

Errors: 400 "Das Entfernen lokaler Zonen muss bestätigt werden." unless
`confirmed` is `true`; 404 "Lokale Zonen nicht gefunden.".

The route exists only where zone editing is configured.

### `POST /api/zones/threshold-offers/dismiss`

Request: JSON body `{"key": string}`, the `key` of an entry of
`threshold_offers` in `GET /api/profile`. The offer stays dismissed for
that value; a different value of the same source is a new offer.

Response: 200 `{"threshold_offers": array}`, the offers still open.

Errors: 409 with reason `offer_unknown` when the key names no open offer.

### `GET /mcp`

Request: none.

Response: 405 with `Allow: POST`.

Errors: 404 while MCP is off, no credential exists or the peer is a
trusted proxy; 403 for an address outside `MCP_ALLOWED_NETWORKS` or a
request with an `Origin` header; 503 `maintenance` during a restore.

### `POST /mcp`

Request: one JSON-RPC 2.0 object (`Content-Type: application/json`,
`Content-Length` at most 256 KiB) with `Authorization: Bearer <token>`.
MCP revision 2026-07-28: `params._meta` names the protocol version and
the client capabilities, matched by the `MCP-Protocol-Version`,
`Mcp-Method` and (for `tools/call`, `prompts/get`, `resources/read`)
`Mcp-Name` headers. Methods: `server/discover`, `tools/list`,
`tools/call`, `prompts/list`, `prompts/get`, `resources/list`,
`resources/read`, `skills/list`, `skills/get`. A client of revision
2025-11-25 or 2025-06-18 opens with `initialize` instead.

Response: 200 with the JSON-RPC response; 202 without a body for a
notification. A tool's denial or failure is a result with `isError`.

Errors: 404 while MCP is off or no credential exists; 403 for an address
outside `MCP_ALLOWED_NETWORKS` or an `Origin` header; 401 for a missing
or invalid credential; 429 when rate limited; 415, 411 or 413 for the
body; 400 with JSON-RPC `-32022` for an unsupported version, `-32020`
for a missing or mismatched header, `-32602` for missing `_meta` fields;
404 with `-32601` for an unknown method; 503 `maintenance` during a
restore. The client is the socket peer; `X-Forwarded-For` is never read,
and a peer in `TRUSTED_PROXY_IPS` gets 404.
<!-- END GENERATED ROUTES -->

The former `/api/logs/clear` and `/api/diagnostics/clear` aliases are not
registered. Static files and the application shell are served separately from
these API route tables.
