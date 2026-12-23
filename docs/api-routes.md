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
| GET | `/api/auth/status` | Public | no | Current login status. |
| GET | `/api/body/body-fat` | Session | no | The body fats the athlete entered as a percentage, newest first. |
| PUT | `/api/body/body-fat` | Session + CSRF | before access | Save one body fat percentage; one of the same day is replaced. |
| PUT | `/api/body/body-fat/remove` | Session + CSRF | before access | Remove the entered body fat of one day. |
| GET | `/api/body/energy` | Session | no | Resting and daily expenditure per source for one diary day. |
| GET | `/api/body/history` | Session | no | The weight and body fat history of the Körper tab (#4866). |
| GET | `/api/body/skinfolds` | Session | no | The athlete's 3-site skinfold measurements, newest first. |
| PUT | `/api/body/skinfolds` | Session + CSRF | before access | Save one 3-site skinfold measurement; one of the same day is replaced. |
| PUT | `/api/body/skinfolds/remove` | Session + CSRF | before access | Remove the skinfold measurement of one day. |
| GET | `/api/body/weight` | Session | no | The weights the athlete entered by hand, newest first. |
| PUT | `/api/body/weight` | Session + CSRF | before access | Save one weight the athlete entered; one of the same day is replaced. |
| PUT | `/api/body/weight/remove` | Session + CSRF | before access | Remove the entered weight of one day. |
| GET | `/api/bootstrap` | Session | no | Initial authenticated client state. |
| GET | `/api/change-history` | Session | no | One newest-first page of the local change history. |
| POST | `/api/change-history/undo` | Session + CSRF | after access | Apply an undo from the change history. |
| POST | `/api/change-history/undo-batch` | Session + CSRF | after access | Undo the changes of one write together, as a period replacement returns them. |
| POST | `/api/change-history/undo-turn` | Session + CSRF | after access | Undo every tracked write of one Coach turn. |
| GET | `/api/diagnostics` | Session | no | Diagnostic report. |
| POST | `/api/diagnostics/delete` | Session + CSRF | after access | Clear the stored diagnostics. |
| POST | `/api/garmin/disconnect` | Session + CSRF | after access | Connect Garmin with credentials or an MFA code, or disconnect it. |
| GET | `/api/garmin/full-resync` | Session | no | State and outcome of the full resync started in the background. |
| POST | `/api/garmin/full-resync` | Session + CSRF | after access | Start the confirmed full resync in the background (`202` with `operation_id`; `200` `already_running` while one runs). |
| POST | `/api/garmin/login` | Session + CSRF | after access | Connect Garmin with credentials or an MFA code, or disconnect it. |
| POST | `/api/garmin/login/mfa` | Session + CSRF | after access | Connect Garmin with credentials or an MFA code, or disconnect it. |
| POST | `/api/garmin/sync` | Session + CSRF | after access | Queue a Garmin synchronization. |
| GET | `/api/health` | Public | no | Liveness and maintenance state. |
| POST | `/api/login` | Public | no | Create a session. |
| POST | `/api/logout` | Session + CSRF | no | End the current session. |
| GET | `/api/logs` | Session | no | Recent redacted log entries. |
| POST | `/api/logs/delete` | Session + CSRF | after access | Clear the server log. |
| GET | `/api/logs/download` | Session | no | Download the redacted server log as JSON lines. |
| GET | `/api/nutrition/day` | Session | no | Nutrition day summary with macro ranges. |
| PUT | `/api/nutrition/day-mark` | Session + CSRF | before access | Set or clear the athlete's mark of a diary day for the energy model (#4922). |
| POST | `/api/nutrition/entry` | Session + CSRF | after access | Log a meal; returns a `change` undo reference. |
| POST | `/api/nutrition/entry/add-product` | Session + CSRF | after access | Add a saved product to a logged meal as one more component. |
| GET | `/api/nutrition/entry/components` | Session | no | The components of a logged meal, as the edit addresses them (#3948). |
| POST | `/api/nutrition/entry/components` | Session + CSRF | after access | Remove, resize, swap or add components of a logged meal, and change its day, type or time (#3948, #3985, #4270). |
| POST | `/api/nutrition/entry/confirm` | Session + CSRF | after access | Take a draft meal of a meal plan over as eaten (#4932). |
| POST | `/api/nutrition/entry/delete` | Session + CSRF | after access | Delete a logged meal. |
| POST | `/api/nutrition/entry/estimate` | Session + CSRF | after access | Mark a meal's amounts as estimated (restaurant, friends), or clear the mark. |
| POST | `/api/nutrition/entry/relog` | Session + CSRF | after access | Log a stored meal again, or copy a day's meals of one type. |
| POST | `/api/nutrition/entry/session` | Session + CSRF | after access | Link a "Vor/Während der Einheit" entry to a Garmin activity, or to none. |
| GET | `/api/nutrition/plan/groups` | Session | no | The food groups of the plan week and the new foods of a day's drafts (#4993). The diary asks for it after it drew a day with drafts, so the day's own read (`GET /api/nutrition/day`) stays without the week's group read. Its cost is one read of the week's meals and hints plus one lookup of the foods of that day's drafts in the meal log, bounded by their number: only the meals that name those foods are parsed, not the whole diary's usage. |
| GET | `/api/nutrition/pot-cook` | Session | no | What is left of one cooked saved pot, for its log dialog (#5000). |
| POST | `/api/nutrition/pot-cook` | Session + CSRF | after access | Store that a saved pot was cooked today, replacing its earlier cook (#5000). |
| GET | `/api/nutrition/products` | Session | no | Product search, barcode lookup or food database entries. |
| POST | `/api/nutrition/products` | Session + CSRF | after access | Save a confirmed product. |
| PUT | `/api/nutrition/products` | Session + CSRF | before access | Update a confirmed saved product. |
| POST | `/api/nutrition/products/archive` | Session + CSRF | after access | Archive a product. |
| GET | `/api/nutrition/products/cleanup` | Session | no | The products a cleanup with `days` would remove (#3444). |
| POST | `/api/nutrition/products/cleanup` | Session + CSRF | after access | Remove the products not used for `days`, as one undoable run (#3444). |
| POST | `/api/nutrition/products/database/delete` | Session + CSRF | after access | Forget a food database entry. |
| POST | `/api/nutrition/products/database/refresh` | Session + CSRF | after access | Re-check one food database entry or own product online now; gaps fill. |
| POST | `/api/nutrition/products/favorite` | Session + CSRF | after access | Mark or unmark a product as favorite. |
| POST | `/api/nutrition/products/lookup` | Session + CSRF | after access | Look a product up by barcode, or search own products or the food databases. |
| POST | `/api/nutrition/products/not-suggest` | Session + CSRF | after access | Set or clear "nicht vorschlagen" of a product or stored database food: meal plans never propose it (#4993). |
| GET | `/api/nutrition/products/refresh-all` | Session | no | The progress of the current or last run re-checking every product. |
| POST | `/api/nutrition/products/refresh-all` | Session + CSRF | after access | Re-check every product in the background; gaps fill, known values stay. |
| GET | `/api/nutrition/products/reprice` | Session | no | The past meals a correction of one product would change (#4926). |
| POST | `/api/nutrition/products/reprice` | Session + CSRF | after access | Correct the past meals of a product with its current values (#4926). |
| POST | `/api/nutrition/race-plan` | Session + CSRF | after access | Store the fuelling plan of one race day, replacing that day's plan (#4913). |
| POST | `/api/nutrition/race-plan/delete` | Session + CSRF | after access | Remove the fuelling plan of one race day, in the app only (#4913). |
| GET | `/api/nutrition/race-week` | Session | no | The next race's loading, pre-race meal and fuelling plan (#4913). |
| POST | `/api/nutrition/refresh` | Session + CSRF | after access | Run a targeted nutrition refresh. |
| GET | `/api/nutrition/session-fuelling` | Session | no | The long sessions of the last weeks with their fuelling (#4912). |
| POST | `/api/nutrition/session-tolerance` | Session + CSRF | after access | Store the gut tolerance of one fuelled session, replacing its mark (#4925). |
| GET | `/api/nutrition/shopping` | Session | no | The shopping list of the draft meals of today to a chosen day (#4933, #5002). |
| PUT | `/api/nutrition/shopping/check` | Session + CSRF | before access | Mark a row of the shopping list bought or open (#4933, #5002). |
| GET | `/api/nutrition/templates` | Session | no | The saved meals, each for one portion. |
| POST | `/api/nutrition/templates` | Session + CSRF | after access | Create or change a saved meal, with the server's nutrient values. |
| POST | `/api/nutrition/templates/delete` | Session + CSRF | after access | Delete a saved meal; logged diary entries stay as they are. |
| POST | `/api/nutrition/templates/favorite` | Session + CSRF | after access | Mark or unmark a saved meal as favorite (#4993). |
| POST | `/api/nutrition/templates/from-entry` | Session + CSRF | after access | Keep a logged meal as a saved meal. |
| POST | `/api/nutrition/templates/log` | Session + CSRF | after access | Log a saved meal on a day, for a number of portions or cooked grams. |
| POST | `/api/nutrition/templates/not-suggest` | Session + CSRF | after access | Set or clear "nicht vorschlagen" of a saved meal: meal plans never propose it (#4993). |
| GET | `/api/nutrition/week` | Session | no | Nutrition week summary of the closed days before today. |
| GET | `/api/nutrition/week-templates` | Session | no | The saved week templates (#5004). |
| POST | `/api/nutrition/week-templates` | Session + CSRF | after access | Save the eaten meals of the last 7 days as the template of a week type. |
| POST | `/api/nutrition/week-templates/apply` | Session + CSRF | after access | Plan a week template as draft meals. |
| POST | `/api/nutrition/yazio/check` | Session + CSRF | after access | Explicitly check Yazio authentication; the result is kept in memory. |
| GET | `/api/nutrition/yazio/status` | Session | no | Last local Yazio authentication check, without contacting Yazio. |
| GET | `/api/privacy/backup` | Session | no | Download the encrypted database backup. |
| POST | `/api/privacy/delete` | Session + CSRF | after access | Delete the local athlete data after the typed confirmation (`confirm`). |
| GET | `/api/privacy/delete/preview` | Session | no | Preview of the local data deletion. |
| GET | `/api/privacy/export` | Session | no | Download the privacy export archive. |
| POST | `/api/privacy/restore` | Session + CSRF | no | Restore a database backup; ends every session. |
| GET | `/api/profile` | Session | no | The athlete's profile. |
| PUT | `/api/profile` | Session + CSRF | before access | Patch only the submitted profile fields. |
| GET | `/api/providers/connections` | Session | no | Last local connection check per provider, without contacting any provider. |
| POST | `/api/providers/{provider}/check` | Session + CSRF | after access | Explicitly run one bounded read-only connection check for an Intervals.icu, Garmin or Wahoo provider and record an in-memory result. |
| GET | `/api/push` | Session | no | Read the push switches and whether this device is subscribed. |
| POST | `/api/push/key` | Session + CSRF | after access | Return the public VAPID key a browser subscribes with. |
| POST | `/api/push/preferences` | Session + CSRF | after access | Switch notification types on or off. |
| POST | `/api/push/subscribe` | Session + CSRF | after access | Store this device's push subscription. |
| POST | `/api/push/unsubscribe` | Session + CSRF | after access | Remove this device's push subscription. |
| GET | `/api/readiness` | Public | no | Readiness status; 503 while not ready. |
| PUT | `/api/settings/credentials` | Session + CSRF | before access | Save or clear provider credentials in the encrypted database. |
| GET | `/api/settings/mcp` | Session | no | List the MCP credentials and whether MCP is enabled. |
| POST | `/api/settings/mcp` | Session + CSRF | after access | Create an MCP credential and show its token once. |
| POST | `/api/settings/mcp/{id}/revoke` | Session + CSRF | after access | Revoke an MCP credential; its next request is refused, and the sync and refresh jobs its calls queued that have not started are cancelled. |
| GET | `/api/state/events` | Session | no | Authenticated state event stream. |
| POST | `/api/sync/jobs` | Session + CSRF | after access | Queue a sync job. |
| GET | `/api/sync/jobs/{id}` | Session | no | Result of one sync job. |
| GET | `/api/sync/status` | Session | no | Synchronization status. |
| GET | `/api/wahoo/callback` | Public | no | Wahoo OAuth redirect target; answers 302 to the app. |
| POST | `/api/wahoo/connect` | Session + CSRF | after access | Start the Wahoo OAuth connection or disconnect Wahoo. |
| POST | `/api/wahoo/disconnect` | Session + CSRF | after access | Start the Wahoo OAuth connection or disconnect Wahoo. |
| GET | `/mcp` | MCP bearer | no | Refuse the MCP event stream; this server answers in JSON only. |
| POST | `/mcp` | MCP bearer | inside, after the network check | Answer one MCP JSON-RPC request from an allowed client. |

## Route contracts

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
usual steps and digestion and nothing counted so far) and `carbs_g` (the
day's carbohydrate range, `[low, high]`; null without a weight). With
tomorrow as `date` only that part answers, with `day_partial` true, from
today's read.

Response: 200 with `end` (yesterday, where the windows end), `day` (the
day the source rows show) and `day_partial` (true for today, whose values
are still partial; today `device` takes the newest full day's resting
kcal of the 7 days before as `resting_kcal`, named by `resting_from`, or
has none with `resting_missing` `no_recent_resting`), `expected_total_kcal`
(today only, else null: the outlined source's total with the latest
window's mean steps and digestion and the sport so far plus today's
planned units not yet done, costed from their planned duration (strength
without one: the 28 days' mean strength duration, #5128); a done
session takes the unit of its sport nearest its duration, #5110; null while a part is
unknown),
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
`met` it set and `kcal`, #3530), `day_sports` (the day's sessions by start
with `sport`, its German `label`, `start` as `HH:MM` or null, `duration_min`,
net `kcal` or null and the `method` that priced it; with every session priced
their kcal add up to the Sport value, #4946), `flagged` (meals marked as estimated: `days` in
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
total), `basis` (#5109: `expected` today, `so_far` today without an
`expected_total_kcal`, else `day`), `total_kcal` (with `expected` the
`expected_total_kcal`, else that row's `total_kcal` of `day`), `target_kcal`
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
#4457; while it ends inside one, the formula rows' everyday leaves that
session's share up to its end and Garmin's stays pending, #5153), and
`day_steps` (#5160; the day's `steps` and `floors` from its Garmin
summary, sessions included, each only when reported, null with neither).
`fit_scale` holds `28d` and
`91d`; `period=182d` or `period=365d` adds that period (6 or 12 months)
with its own read, which no other request pays for (#3711).

Errors: 400 "Das Datum fehlt oder ist ungültig."; 400 "Der Tag liegt in
der Zukunft.".

### `GET /api/body/history`

Request: optional query `days` (`91`, `182` or `365`); no body.

Response: 200 with `version`, `default_window`, `preferred_providers`
(`weight_kg`, `body_fat_pct`), `composition` (Garmin's newest value of
each body-composition kind with `value`, `unit`, `date` and `source`)
and `windows`: without `days` (or with 91) `28d` and `91d`, else the
one window `182d` or `365d`; each with `start`, `end`, `days` and
`metrics` `weight_kg` and `body_fat_pct`, one series each with
`source`, `source_provider` (null for the athlete's own entries),
`unit`, `edge_means`, `weekly` and `points` per day (`date`, `value`
null on a day without one, else with `observed_at`, `synced_at` and
`source_label`).

Errors: 400 "Der Zeitraum ist ungültig.".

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
The date must not be in the future. A repeated `Idempotency-Key` header
(UUID) answers the stored result and writes nothing; the same key on
another path answers 409.

Response: 200 as `GET /api/body/skinfolds`, plus `remote` (the Garmin
Connect outcome).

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
keys include `state_versions`, `app`, `profile`, `garmin`, `intervals`,
`wahoo`, `sync`, `sync_settings`, `configured` and `credentials`.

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

Request: JSON body `{"change_id": string, "expected_current_hash":
string}`. `change_id` is the change-history entry (36 characters, `0-9`,
`a-f`, `-`); `expected_current_hash` is the hash from the undo preview
and is required, a missing or different one answers 409.

Response: 200 `{"status": "undone", "change_id": string, "entity_type":
string, "entity_id": string, "remote_untouched": true}`.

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

### `GET /api/diagnostics`

Request: no body.

Response: 200 with the redacted report of `DiagnosticReportService.report`,
read from one database snapshot. Top-level keys include `generated_at`,
`app`, `runtime`, `recovery_copies`, `backup`, `configuration`,
`coach_commands`, `sync`, `garmin`, `wahoo`, `provider_freshness`,
`database`, `energy_balance`, `nutrition_expenditure_gaps`, the
`garmin_*` sections (`garmin_errors`, `garmin_day_steps`,
`garmin_daily_calories`, `garmin_summary_keys`, `garmin_body_push`,
`garmin_change_check`, `garmin_calls`, `garmin_intervals_mirror`),
`intervals_nutrition_push`, `wahoo_weight_push`,
`push_notifications`, `mcp`, `logs` (recent warnings, errors
and INFO entries), `debug_capture` (status and captured request and
response shapes) and `note`. A section that cannot be built is
`{"status": "unavailable"}`.

Errors: none beyond the common ones.

### `POST /api/diagnostics/delete`

Request: no body.

Response: 200 with `ok` (`true`) and `entries` (`0`): the captured
technical diagnostic entries are emptied.

Errors: 500 "Diagnose konnte nicht gelöscht werden." when clearing fails.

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

### `GET /api/garmin/full-resync`

Request: no body; registered for `/api/garmin/full-resync`, the
path names the provider.

Response: 200 with `running`, `status` (progress text while
running, else null), `last_resync_at`, `last_error` and `outcome`
(null until a run of this process ends, then `operation_id`,
`status` and, after a failure, `reason`).

Errors: none beyond the common ones.

### `POST /api/garmin/full-resync`

Request: JSON body `{"confirm": "FULL_RESYNC"}`, required. Registered for
`/api/garmin/full-resync`; the path names the provider.

Response: 202 with `status` (`"started"`), `source` (the provider id) and
`operation_id`; or 200 with `status` `"already_running"`, `source` and the
`operation_id` of the run in progress. Progress is read with the GET
route of the same path.

Errors: 400 "Zum vollständigen Resync muss FULL_RESYNC bestätigt werden."
when `confirm` is not `FULL_RESYNC`; 503 `not_configured` when Garmin is
not set up: "Garmin ist nicht eingerichtet. Unter Mehr → Anbindungen bei
Garmin anmelden oder einen Schlüssel der Garmin Personal API
hinterlegen."

### `POST /api/garmin/sync`

Request: registered for `/api/garmin/sync`, with a JSON object body
(required, `{}` suffices): optional `days` (integer, `-1` for all
history or 1 to 90; default the stored Garmin sync period), which is
also stored as the new period.

Response: 202 with the queued job (as `GET /api/sync/jobs/{id}`: `id`,
`provider`, `type`, `status`, `progress`, `items`, ...), a `refresh` job
requested by `user`. Its payload holds `reason` `manual` and the applied
`days`.

Errors: 400 "Der Synchronisationszeitraum muss eine ganze Zahl sein." when
`days` is not an integer, or "Der Zeitraum für garmin muss -1 oder
zwischen 1 und 90 Tagen liegen." when it is out of range; 409
`not_configured` ("Garmin ist nicht eingerichtet. Unter Mehr →
Anbindungen bei Garmin anmelden oder einen Schlüssel der Garmin Personal
API hinterlegen.") when Garmin is not set up.

### `GET /api/health`

Request: no body.

Response: 200 with `status` (`"ok"`) and `maintenance` (`active` boolean,
true during a restore; `running_operations` count).

Errors: none beyond the common ones.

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

### `GET /api/nutrition/day`

Request: query `date` (`YYYY-MM-DD`, default today).

Response: 200 `{"ok": true, ...}` with the day of `get_day_summary`: `date`,
`total_kcal`, `total_carbs_g`, `total_protein_g`, `total_fat_g`,
`total_sugar_g`, `total_fiber_g`, `total_salt_g`, `total_saturated_fat_g`,
`known_macro_totals`,
`known_intake_totals`, `entries_without_macros`, `entry_count`, `entries` and
`energy_expenditure`, `sessions` (the day's Garmin activities: `id`, `sport`,
`started_at_local`, `elapsed_duration_s`; each `pre_session` or `during_session`
entry also has `session`, its chosen link or else the one its time falls around,
those fields plus `automatic`, or null) and, when Garmin reports any, `hydration` (`intake_ml`,
`goal_ml`, `sweat_loss_ml`, `activity_intake_ml`, `source`); a
macro total is `null` unless every entry reports it. `macro_ranges` maps
`protein_g`, `carbs_g` and `fat_g` to `[low, high]` where weight and training
calendar allow it. `drafts` lists the day's draft meals of a meal plan (#4932),
entries with `planned` true that no total, range or sync counts; a past day
has none. `plan` (a day with drafts from today to today + 7, else null)
holds `proposed` (the drafts' sums), `eaten`, `total` (both together),
`against_targets` (kcal, carbs_g, protein_g and fat_g, each `value`,
`target`, `status` below, within, above or unknown), `protein_target` and
`targets`, as the MCP tool `check_meal_plan` returns them for the same day,
`energy_availability` (`kcal_per_kg_ffm`, `training_kcal_estimate`, `status`
below_30, below_45 or null) when the fat-free mass and the day's training
estimate are known, `planned_deficit` (`kcal`, `protected` where true,
`reason`) with the goal "lose" (#4997), `evening_carbs` (`carbs_g`, `min_g`,
`reason`, `session`, as `check_meal_plan`) the evening before a long or hard session
(#5060), and `target_changed` (`planned_with`, `now`,
`fields`) when the target moved since the day's drafts were saved (#4994).

Errors: 400 "Ungültiges Datumsformat '{value}'. Erwartet wird YYYY-MM-DD." for
an invalid `date`.

### `PUT /api/nutrition/day-mark`

Request: JSON body `{"date": "JJJJ-MM-TT", "mark": "complete" | "exclude" |
null}`. `complete` makes the day count with at least one entry, whatever
its entries and intake; `exclude` keeps it out of every figure built on
complete days, its weigh-in stays; `null` clears the mark, so the
completeness rule decides again. Only today and past days. The same mark the
MCP tool `set_diary_day_mark` stores.

Response: 200 `{"ok": true, "date", "mark", "change"}` with the mark after
the call and the undo reference; `change` is `null` when nothing changed.

Errors: 400 `invalid_day_mark` for an unknown field or mark, a bad date or a
day after today; 400 `day_mark_without_entries` for `complete` on a day
without entries.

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
`source` (`manual`, `voice`, `photo`, `coach`; anything else is
`manual`), `planned` (`true` saves a draft meal for today to today + 7 that
counts nowhere until it is taken over, #4932; else 400 `draft_out_of_range`),
`packaging_label` (`true` marks label values), `food_ingredients`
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
the client sends none. The meal becomes a composite; a description that starts
with an amount in g, ml, portions or packages is rebuilt from the components ("166 g Brötchen, 14 g Salami"),
any other name stays; templates and saved meals are not changed.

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

### `POST /api/nutrition/entry/confirm`

Request: JSON body `{"id": string}`, the draft's entry id.

Response: 200 `{"ok": true, "entry", "change"}`; the entry now counts
everywhere at the time of the tap, with `remote_intervals` when its day's
totals go to Intervals.icu; `change` is the undo reference.

Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht
gefunden."; 409 `not_a_draft` "Die Mahlzeit ist schon erfasst."; 409
`draft_in_future` "Ein Entwurf eines späteren Tages kann noch nicht gegessen
sein."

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

### `POST /api/nutrition/entry/relog`

Request: JSON body `{"id": string, "meal_date": string, "meal_type": string}`
copies one entry, or `{"from_date": string, "meal_type": string,
"meal_date": string}` copies every meal of that type of that day (at most 20).
`meal_date` defaults to today; `meal_type` is `breakfast`, `lunch`, `dinner` or
`snack` and, with `id`, moves the copy into that meal. Values, nutrient basis
and estimate flag are the stored ones; a meal of today without a named time
takes its type's default time, as `POST /api/nutrition/entry`. A repeated
`Idempotency-Key` header (UUID) answers the stored result and writes nothing;
the same key on another path answers 409. `{"ids": [string], "planned": true,
"meal_date": string}` copies the chosen eaten entries of any day as draft meals
(#5004) of `meal_date`, each at its time and meal type, with the stored values
and nutrient basis; the draft rules of `POST /api/nutrition/entry` apply
(today to today + 7). A draft is no source, and nothing is sent to
Intervals.icu.

Response: 200 `{"ok": true, "entries", "changes", "remote"}`; `changes` are the
undo references of the new entries, in order.

Errors: 404 "Mahlzeit nicht gefunden."; 404 "An diesem Tag gibt es keine
Mahlzeit dieser Art."; 400 for a bad date or meal type as in
`POST /api/nutrition/entry`; 400 "ids (eine Liste) und planned true sind
erforderlich."; 400 "Nur erfasste Mahlzeiten lassen sich als Entwurf
kopieren."; 400 `draft_out_of_range` "Entwürfe gibt es nur für heute bis in
sieben Tagen.".

### `POST /api/nutrition/entry/session`

Request: JSON body `{"id": string, "session_id": string or null}`; `id` is the
entry id, `session_id` a Garmin activity id, `null` for "no session". The
choice is kept and wins over the entry's time (#4912).

Response: 200 `{"ok": true, "entry", "change"}` with the updated entry and the
undo reference.

Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht gefunden.";
400 `session_not_found` "Einheit nicht gefunden."; 400 "Eine Einheit kann nur bei
„Vor/Während der Einheit“ gesetzt werden." for another meal type; 400
"session_id ist erforderlich." without the key.

### `GET /api/nutrition/plan/groups`

Request: query `date` (`YYYY-MM-DD`, default today), the day whose drafts
are named.

Response: 200 `{"ok": true, "from", "to", "floors", "fat_sources",
"saturated", "unknown", "new_foods"}`. `from` to `to` is today to today + 6: its eaten
and planned meals (today's drafts past their time left out). `floors` has
one row per weekly floor (`vegetables_fruit`, `nuts_seeds`, `plant_oil`,
`legumes`, `fish`) with `floor_g`, `known_g` and `status` (`reached` or
`open`); `fat_sources` has `g` and `share_of_fat_pct` (`null` unknown);
`saturated` is the saturated fat of the components that state it (#5045; left
out when none does): `g`, `known_fat_g` (the fat of those components),
`share_of_known_fat_pct`, `share_of_energy_pct` (each left out without its
base) and `entries_without` (meals with a component whose saturated fat is
unknown, never counted as 0); `unknown` has `entries` and `kcal` of the meals whose group or grams are
unknown, so a floor reads from its known grams only. `new_foods` maps the
id of each draft of `date` that holds a food no confirmed meal ever used to
the names of those foods. Reads only.

Errors: 400 "Ungültiges Datumsformat '{value}'. Erwartet wird YYYY-MM-DD." for
an invalid `date`.

### `GET /api/nutrition/pot-cook`

Request: query `id`, the saved meal's id.

Response: 200 `{"ok": true, "pot", "note"}`; `pot` is `null` without a cook
of the last 3 days or when nothing is left, else `name`, `template_id`,
`cooked_on`, `cooked_weight_g`, `remaining_g` (the cooked weight minus the
cooked grams eaten since the cook day), `planned_g` (its draft meals from
today, never subtracted), `use_by` (the cook day + 3 days),
`name_derived_g` (grams of entries read from the meal's name, logged before
the link existed) and `unknown_entries` (entries whose grams could not be
read). `note` says the rest holds only when every portion is logged.

Errors: 400 `invalid_pot_cook` for a missing `id`.

### `POST /api/nutrition/pot-cook`

Request: JSON body `{"id": string, "cooked_weight_g": number}`; `id` is a
saved meal with a `cooked_weight_g`; `cooked_weight_g` (above 0 up to 50000)
is the weight of this cook and defaults to the saved meal's own. The cook
day is the local today. The same cook the MCP tool `save_pot_cook` stores.

Response: 200 `{"ok": true, "pot_cook", "change"}` with the cook (`name`,
`cooked_on`, `cooked_weight_g`) and the undo reference; `change` is `null`
when the same cook was already stored today.

Errors: 400 `invalid_pot_cook` for an unknown field, a bad `id` or a weight
outside the range; 400 `not_a_pot` for a saved meal without a cooked
weight; 404 "Gespeicherte Mahlzeit nicht gefunden.".

### `GET /api/nutrition/products`

Request: query `q` (search text, optional), `source`, `scope` and `barcode`,
checked in this order. `source=database` lists the stored food database entries
(at most 50, newest first without `q`). `scope=all` lists own products and
stored database foods matching `q`, each with `usage_count` (the logged meals
that used it): the best name matches of `q` first, then the most used, then by
name (#3435). With `audit=1` each product also has `audit` (#4923), the
findings of the read-only product audit, empty when none: `{"kind":
"kcal_mismatch", "stored", "computed"}`, `{"kind": "off_drift", "fields":
[{"field", "stored", "current"}]}` (from the last "Alle aktualisieren" run),
`{"kind": "uncertain_label", "confidence"}` and `{"kind": "duplicate",
"with": {"id", "name", "brand", "origin"}}`. The checks run in memory over
the whole catalog, with no network call; only the Produkte list asks for
them. A `barcode` looks the product up, local
first, then the food databases. Otherwise the active own products matching `q`,
favorites first, at most 50.

Response: 200. `source=database`: `{"ok": true, "foods"}`, each food with
`missing_fields`. `scope=all` and the plain list: `{"ok": true, "products"}`;
an own product has `food_group` while the athlete set one (#4993), and each
product of `scope=all` has `group` when its food group is known (that tag,
else the BLS code's or stored categories').
Barcode: `{"ok": true, "foods", "product", "local", "source"}` with `source`
`local`, `yazio` or `open_food_facts`, plus a `notice` for a database hit.

Errors: none beyond the common ones.

### `POST /api/nutrition/products`

Request: JSON body `{"confirmed": true, "product": {...}}`, or the product
fields next to `confirmed`. Product fields: `name` (required, at most 200
characters), `brand` (cut to 120), `barcode` (8, 12, 13 or 14 digits, else
dropped), `basis_amount` (above 0 up to 10000) and `basis_unit` (`g`, `ml`,
`portion`), both required, `kcal`, `carbs_g`, `protein_g`, `fat_g`, `sugar_g`,
`fiber_g`, `salt_g`, `saturated_fat_g` (0 to 10000, empty is unknown), `caffeine_mg` (0 to 1000
per basis, empty is unknown), `food_group` (an own product's food group: one of
`vegetables`, `fruit`, `juice`, `legumes`, `nuts_seeds`, `plant_oil`,
`plant_spread`, `butter`, `whole_grain`, `grain`, `potatoes`, `dairy`, `fish`,
`meat`, `sausage`, `egg`; empty is automatic, #4993), `confidence` (clamped to 0
to 1), `source` (`packaging_label` default, `manual`, `open_food_facts`,
`yazio`, `bls`, `fddb_export`), `source_url` (cut to 500), `external_id` (cut to
200), `id` (saves over that product) and `status` (`active` or `archived`).
Saving a new product with a barcode fills its empty fields from the stored
database foods of that barcode.

Response: 200 `{"ok": true, "product", "change"}` with the stored product and
the undo reference.

Errors: 400 `confirmation_required` "Das Produkt muss ausdrücklich bestätigt
werden."; 400 `invalid_food_extraction` "Ein Produktname ist erforderlich.",
"Ungültiger Wert für {field}." (also an unknown `food_group`), "Ungültige Bezugsmenge.", "Bezugsmenge muss
zwischen 0 und 10000 liegen." or "Bezugsmenge und Einheit sind erforderlich.";
400 "Ungültige Produktquelle."; 409 `nutrition_product_barcode_conflict` "Diese
EAN ist bereits einem lokalen Produkt zugeordnet."

### `PUT /api/nutrition/products`

Request: JSON body `{"id": string, "confirmed": true, ...}` with the fields to
change, as for the product save; they are merged into the stored product. For a
stored database food only the nutrient values (`kcal`, `carbs_g`, `protein_g`,
`fat_g`, `sugar_g`, `fiber_g`, `salt_g`, `saturated_fat_g`) and the sizes (`portion_amount`,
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
An own product without EAN fills from the BLS food its name names (#5099).

Response: 200 for an own product: `{"ok": true, "product", "notice", "change"}`
(`change` only when fields were filled); for a database food: `{"ok": true,
"food"}` with `missing_fields` and a `notice` when a source was skipped. Both
carry `saturated_filled`, the past meals given its saturated fat, and
`saturated_change`, that fill's undo reference or null (#5093).

Errors: 409 `nutrition_product_archived` "Archivierte Produkte werden nicht
aktualisiert."; 400 `nutrition_product_barcode_missing` "Keine EAN und kein
eindeutiger BLS-Name. EAN unter Bearbeiten eintragen."; 404
`food_not_found` "Datenbankeintrag nicht gefunden."; 409 `not_configured` "Yazio
ist nicht eingerichtet." for a Yazio food without credentials; 502
`food_database_unavailable` "Der Datenbankeintrag konnte nicht aktualisiert
werden."

### `POST /api/nutrition/products/favorite`

Request: JSON body `{"id": string, "favorite": boolean}`; `id` may also be
the id of a database food a search returned (`bls:...`, `off:...`,
`yazio:...`) that is not stored yet: it is stored first, then marked.

Response: 200 `{"ok": true, "product"}` with the updated product.

Errors: 400 "favorite muss true oder false sein."; 404
`nutrition_product_not_found` "Produkt nicht gefunden."; 404
`food_not_found` "Lebensmittel nicht gefunden." for an unknown database id.

### `POST /api/nutrition/products/lookup`

Request: JSON body `{"barcode": string}` (own product first, then the databases)
or `{"query": string}` (alias `q`, at least 2 characters). A name query without
`online` asks no provider and answers with the own products only. With `"online":
true` it skips the own products and searches Open Food Facts, BLS and, when
configured, Yazio for the term (#4951); the athlete asks for this with "Online
suchen", never per keystroke. A `source` field is ignored: an online search always
asks every source.

Response: 200 `{"ok": true, "foods", "product", "local", "notice"}`; `product` is
the first hit or `null`. The `source` key exists only on own-product answers
(`local: true`, `source: "local"`) and barcode answers. An online answer has
`local: false`, `failed_sources` (the sources `open_food_facts`, `bls`, `yazio`
that failed; the others' hits stay), `failed_reasons` (their error reasons by
source) and `hints`, the notices for the status line (partial BLS hits, Yazio
login or version problem); each online hit has `group` when its food group is
known (#4993).

Errors: 400 "Suchbegriff muss mindestens 2 Zeichen enthalten." without a barcode
and a query of fewer than 2 characters; 400 "Suchbegriff muss 2 bis 120 Zeichen
enthalten." for a longer online query; 400 "online muss true oder false sein."
for another `online` value.

### `POST /api/nutrition/products/not-suggest`

Request: JSON body `{"id": string, "not_suggest": boolean}`.

Response: 200 `{"ok": true, "product", "change"}`; `product.not_suggest` is
true while set and absent otherwise; `change` is the undo reference
and absent when nothing changed.

Errors: 400 "not_suggest muss true oder false sein."; 404
`nutrition_product_not_found` "Produkt nicht gefunden."

### `GET /api/nutrition/products/refresh-all`

Request: no query, no body.

Response: 200 `{"running": bool}`, after a start also `total`, `done`,
`filled`, `unchanged`, `skipped` (own products without an EAN),
`failed`, `drifting` (own products whose values differ from the Open Food
Facts values fetched in the run, #4923), `unchecked` (own products with an
EAN not compared because the newest stored entry of the EAN is no Open Food
Facts entry fetched in the run), `started_at` and, once ended,
`finished_at`.

Errors: none beyond the common ones.

### `POST /api/nutrition/products/refresh-all`

Request: JSON object; its content is ignored. A run already in progress
is not started again.

Response: 200 as `GET /api/nutrition/products/refresh-all`.

Errors: none beyond the common ones.

### `GET /api/nutrition/products/reprice`

Request: query `id`, the product or stored database food. Nothing is written.

Response: 200 `{"product": {"id", "name"}, "count", "days", "entries",
"totals"}`; each entry `id`, `meal_date`, `meal_type`, `kcal_before` and
`kcal_after`, newest first; `totals` the signed change of `kcal`, `carbs_g`,
`protein_g` and `fat_g`. Only meals that hold other values than the product
has now are listed; an archived product lists none.

Errors: 400 `invalid_product_id` "Produkt-ID fehlt."; 404
`nutrition_product_not_found` "Produkt nicht gefunden.".

### `POST /api/nutrition/products/reprice`

Request: JSON body `{"id": string, "confirmed": true}`. The server finds the
meals itself, as the preview does, and keeps each component's amount and unit.
This rewrites past snapshots on the athlete's explicit request. Every changed
day is marked for the Intervals.icu nutrition totals like any edit of an old meal.

Response: 200 `{"ok": true, "count", "change"}`, plus `remote_intervals` when
Intervals.icu is set up; `change` undoes the whole run through
`POST /api/change-history/undo` (null when no meal changed).

Errors: 400 `confirmation_required` "Die Korrektur muss ausdrücklich bestätigt
werden."; 400 `invalid_product_id` "Produkt-ID fehlt."; 404
`nutrition_product_not_found` "Produkt nicht gefunden."; 400
`change_history_limit` "Die Korrektur ist zu groß, um sie rückgängig machen zu
können.".

### `POST /api/nutrition/race-plan`

Request: JSON body `{"race_date": "YYYY-MM-DD", "race_name": string,
"start_time": "HH:MM" or null, "duration_s": number or null,
"target_carbs_g_per_h": number or null, "items": [{"minute": integer,
"product": string, "carbs_g", "volume_ml", "sodium_mg"}]}`; the amounts are
optional. The same plan the MCP tool `save_race_fuelling_plan` stores.

Response: 200 `{"ok": true, "plan", "change"}` with the stored plan and the
undo reference; `change` is `null` when the plan was already stored as sent.

Errors: 400 `invalid_race_plan` for unknown fields, a race day in the past,
a bad time or number, or more than 60 steps.

### `POST /api/nutrition/race-plan/delete`

Request: JSON body `{"race_date": "YYYY-MM-DD"}`. No MCP tool deletes a plan.

Response: 200 `{"ok": true, "deleted", "change"}` with the removed plan and
the undo reference that puts it back.

Errors: 400 `invalid_race_plan` for a bad date; 404 `race_plan_not_found`.

### `GET /api/nutrition/race-week`

Request: no query.

Response: 200 `{"ok": true, "race"}` with `race` `null` when neither the
Intervals.icu calendar window holds an A race nor a plan is stored from
today on; else also `weight_kg` (the last weigh-in, or `null`),
`loading` (the 2 days before: `date`, `g_per_kg` `[10, 12]`, `target_g`,
`carbs_g` logged so far, `entries`, `entries_without_carbs`, `fiber_g`,
`fat_g`), `loading_foods` (own products and saved meals of the last 12
weeks with 20 g carbohydrate or more per portion and a known fibre value,
best carbohydrate per gram fibre first, at most 10: `name`, `carbs_g`,
`fiber_g`, `carbs_per_fiber_g`, `null` without fibre),
`pre_race_meal` (`g_per_kg` `[1, 4]`, `hours_before` `[4, 1]`,
`target_g` and the race-morning entries 4 to 1 h before the plan's
start), `plan` (the stored plan or `null`), `plan_g_per_h`, `advised`
(the carbohydrate step of the plan's duration) and `rehearsal`
(`status` `rehearsed`, `not_rehearsed` or `no_target`: a run reached 90 %
of the plan's g/h and was marked `good`; `best_g_per_h`, `best_date`,
`best_tolerance` the mark of that best run or `null`, `needed_g_per_h`)
and `caffeine` (`null` without a plan; else `steps` with `minute`, `product`,
`mg` and `above_efsa_single`, `total_mg` of the known steps,
`unknown_steps`, `mg_per_kg`, `above_max` and `reference` with
`pre_mg_per_kg`, `pre_minutes_before`, `late_mg_per_kg`, `max_mg_per_kg`,
`efsa_single_mg` and `efsa_day_mg`). Unknown values are `null`, never 0.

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

Request: no query.

Response: 200 `{"ok": true, "weeks", "source", "sessions", "products"}`;
`products` is the table per product eaten during the listed sessions
(`name`, `sessions`, `max_g_per_h`, `good`: in how many sessions the
athlete marked it `good`, #4925); `sessions` are
the activities of at least 90 minutes, or with a linked entry, from the
Garmin activity list of the last 8 weeks,
newest first, each with `id` (the Garmin activity id), `sport`,
`started_at_local`, `duration_s`, `advised` (the carbohydrate step:
`step`, `low_g`, `high_g`, `established_max_g` above 2.5 h), `during`
(`entries`, `carbs_g`, `carbs_g_per_h`, `volume_ml`, `ml_per_h`,
`entries_without_volume`, `sodium_mg_per_h` from logged salt,
`sweat_loss_ml_per_h` from Garmin), `before` (`entries`, `carbs_g`,
`carbs_g_per_kg`, `minutes_before`) and `entries` (`id`, `side`,
`description`, `carbs_g`, `volume_ml`, `linked`, `products`: each product
or database food of the entry as `key` and `name`) and `tolerance`
(`mark` `good`, `mild` or `stopped` and `symptoms`, or `null` unmarked).
Unknown values are `null`, never 0.

Errors: none beyond the common ones.

### `POST /api/nutrition/session-tolerance`

Request: JSON body `{"garmin_activity_id": string, "mark": "good" | "mild" |
"stopped", "symptoms": [...]}`; `symptoms` is optional, a list of
`nausea`, `stitch`, `bloating`, `diarrhoea` and `reflux`. The same mark the
MCP tool `save_session_tolerance` stores; a mark can be changed, never
removed.

Response: 200 `{"ok": true, "tolerance", "change"}` with the stored mark
(`garmin_activity_id`, `mark`, `symptoms`, `updated_at`) and the undo
reference; `change` is `null` when it was already stored as sent.

Errors: 400 `invalid_tolerance` for an unknown field, mark or symptom,
400 `session_not_found` for an activity not in the Garmin activity list.

### `GET /api/nutrition/shopping`

Request: optional query `until`, an ISO day of today to today + 7 (default
today + 7).

Response: 200 `{"ok": true, "start", "end", "items", "without_product",
"leftovers", "open"}`. `items` has one row per saved product or database
food and unit: `key`, `kind` (`product` or `food`), `name`, `amount` (the
total of every draft's components) with `unit`, `packages` (whole packages,
`null` unless the saved product's package size is known in that unit) with
`package_size` (`amount`, `unit`), `meals` (the drafts it stands in),
`bought` (the amount the athlete checked off, `null` if none),
`open_amount` with `open_packages` (what is still to buy: all of `amount`
until bought, the difference when more is planned than was bought) and
`checked` (bought and nothing left to buy). `without_product` lists drafts
and components without a product as `key`, `name`, `meals` and `checked`.
`leftovers` lists per checked row with a known package size what its
whole packages leave over (`key`, `name`, `amount`, `unit`). `open` counts
the rows not checked. Reads only.

Errors: 400 `invalid_shopping_range` for an `until` outside today to today + 7.

### `PUT /api/nutrition/shopping/check`

Request: JSON body `{"key": string, "checked": boolean, "until"?: day}`;
`key` is a row's `key` of `GET /api/nutrition/shopping`, `until` the day
the list was read to (default today + 7). Checking stores the row's
total as the amount bought; unchecking clears it. The mark goes with the
row. The same call again changes nothing.

Response: 200 the list as `GET /api/nutrition/shopping` with that `until`.

Errors: 400 `invalid_shopping` "key und checked sind erforderlich."; 400
`invalid_shopping_range` for an `until` outside today to today + 7; 404
`unknown_shopping_item` "Der Posten steht nicht mehr auf der Liste.".

### `GET /api/nutrition/templates`

Request: no query, no body.

Response: 200 `{"templates"}`; each template has `id`, `name`,
`description`, `meal_type`, `kcal`, `carbs_g`, `protein_g`, `fat_g`,
`source`, `nutrition_basis` and `updated_at`; a batch meal also has
`cooked_weight_g`, and its values are the whole pot's; `favorite` and
`not_suggest` are true while set and absent otherwise (#4993).

Errors: none beyond the common ones.

### `POST /api/nutrition/templates`

Request: JSON body of the Coach tool `save_nutrition_template`: `name` (1 to 120
characters, unique), optional `id` (changes that saved meal), `description`,
`meal_type` and either `components` (1 to 20 items as in `POST
/api/nutrition/entry`, calculated by the server) or `food_ingredients`, or
the values `kcal`, `carbs_g`, `protein_g`, `fat_g`. Optional
`cooked_weight_g` (above 0 up to 50000) marks a batch meal: its values are
the whole pot's (up to 50000 kcal and 5000 g per nutrient, instead of
10000 kcal and 1000 g) and this is the pot's weighed cooked total in grams;
an update without it keeps it, `null` clears it. A saved meal never
changes diary entries already logged.

Response: 200 `{"ok": true, "template", "change"}`; `change` is the undo
reference of the saved meal.

Errors: 400 "Mahlzeitname muss 1 bis 120 Zeichen enthalten."; 409 "Dieser
Mahlzeitname ist bereits vergeben. Lies die Vorlage und ändere sie
gezielt."; 400 "Das gegarte Gesamtgewicht muss eine Zahl größer als 0 und
höchstens 50000 g sein."; 400 "Maximal 200 gespeicherte Mahlzeiten sind möglich."; 404
"Gespeicherte Mahlzeit nicht gefunden." for an unknown `id`; the component
errors of `POST /api/nutrition/entry`.

### `POST /api/nutrition/templates/delete`

Request: JSON body `{"id": string, "confirmed": true}`.

Response: 200 `{"ok": true, "deleted_id", "change"}`.

Errors: 409 "Das Löschen muss bestätigt werden." without `confirmed: true`;
404 "Gespeicherte Mahlzeit nicht gefunden.".

### `POST /api/nutrition/templates/favorite`

Request: JSON body `{"id": string, "value": boolean}`.

Response: 200 `{"ok": true, "template", "change"}`; `template.favorite` is
true while set and absent otherwise; `change` is the undo reference
and absent when nothing changed.

Errors: 400 "favorite muss true oder false sein."; 404 "Gespeicherte
Mahlzeit nicht gefunden."

### `POST /api/nutrition/templates/from-entry`

Request: JSON body `{"id": string, "name": string}`; `id` is the diary
entry, `name` the saved meal's name (1 to 120 characters, unique). The
entry's values and basis are copied as stored for one portion; a meal in a
session slot becomes a snack.

Response: 200 `{"ok": true, "template", "change"}`.

Errors: 404 "Ernährungseintrag nicht gefunden." for an unknown entry; the
name errors of `POST /api/nutrition/templates`.

### `POST /api/nutrition/templates/log`

Request: JSON body `{"id": string, "portions": number, "cooked_g": number,
"meal_date": string, "meal_time": string, "meal_type": string,
"volume_ml": number, "planned": boolean}`; `planned` true saves a draft meal
for today to today + 7 (#4932, #4978); `portions` is above 0 up to 20 (default 1; for a
batch meal with `cooked_weight_g` the share of the whole pot, 0.25 is a
quarter, and one of `portions` or `cooked_g` is required). `cooked_g` is the weighed amount eaten of a batch meal, above 0 up
to 20 times its `cooked_weight_g`; the entry is `cooked_g / cooked_weight_g`
of the saved values and its description names "350 g von 1850 g". The other
fields are optional and as in `POST /api/nutrition/entry`. The values are
the saved meal's, scaled by the server. A repeated `Idempotency-Key` header
(UUID) answers the stored result and writes nothing; the same key on another
path answers 409.

Response: 200 `{"ok": true, "entry", "change"}`.

Errors: 404 "Gespeicherte Mahlzeit nicht gefunden."; 400 "Ungültige
Portionsanzahl." or "Portionsanzahl muss größer als 0 und höchstens 20
sein."; 400 for `cooked_g` with `portions`, for `cooked_g` on a meal without
`cooked_weight_g`, and for `cooked_g` that is not above 0 or above 20 times
the cooked weight; the date, time and type errors of `POST
/api/nutrition/entry`.

### `POST /api/nutrition/templates/not-suggest`

Request: JSON body `{"id": string, "value": boolean}`.

Response: 200 `{"ok": true, "template", "change"}`; `template.not_suggest`
is true while set and absent otherwise; `change` is the undo
reference and absent when nothing changed.

Errors: 400 "not_suggest muss true oder false sein."; 404 "Gespeicherte
Mahlzeit nicht gefunden."

### `GET /api/nutrition/week`

Request: query `days` (integer, default `7`; `7`, `28`, `91`, `182` or `365`).

Response: 200 `{"ok": true, "start_date", "end_date", "days", "averages",
"balance_kcal", "balance_days", "counted_days", "anomalies",
"expenditure_source"}`. Each item of `days`
has `date`, `intake_kcal`, `expenditure_kcal` (the day's "Aus deinen Daten"
total, `expenditure_source` "own", #3600), `balance_kcal`,
`energy_expenditure` (the wearable's day), the macro totals, the intake
fields and `day_status` (`counted`, `reason`, `mark`, `entries`,
`min_entries`, `min_kcal`; `mark` is the athlete's `complete` or
`exclude` or `null`, `reason` then `marked_complete` or `marked_exclude`;
`null` for a day the energy model does not read, #4922);
unknown values are `null`. `averages` gives `{"value", "days"}` per
field; `counted_days` counts the counted days and `anomalies` lists the
period's likely logging mistakes, newest first.

Errors: 400 "Ungültiger Zeitraum." for a non-integer `days`; 400 "Zeitraum muss
7, 28, 91, 182 oder 365 Tage umfassen." for another number.

### `GET /api/nutrition/week-templates`

Request: no query, no body.

Response: 200 `{"ok": true, "kinds", "templates"}`. `kinds` are the three week
types, each `kind` (`build`, `recovery` or `taper`) and `name` ("Aufbau",
"Erholung", "Tapering"). `templates` are the saved ones, at most one per type:
`kind`, `name`, `days` (7), `meals`, `avg_kcal` (per day with meals) and
`saved_at`.

Errors: none beyond the session check.

### `POST /api/nutrition/week-templates`

Request: JSON body `{"kind": string, "replace": boolean}`. `kind` is `build`,
`recovery` or `taper`. The template holds yesterday and the 6 days before, day
0 the oldest: each eaten meal with its values, nutrient basis, meal type and
time; a draft is never kept. A template of that type is replaced only with
`replace` true.

Response: 200 `{"ok": true, "template", "replaced"}`, `template` as in
`GET /api/nutrition/week-templates`.

Errors: 400 "Ungültige Wochenvorlage. Erlaubt sind: build, recovery, taper.";
400 `week_template_empty` "In den letzten 7 Tagen sind keine Mahlzeiten
erfasst."; 409 `week_template_exists` "Die Vorlage „Aufbau“ gibt es schon;
Ersetzen braucht die Bestätigung.".

### `POST /api/nutrition/week-templates/apply`

Request: JSON body `{"kind": string, "start_date": string, "days": [int]}`;
`start_date` (`YYYY-MM-DD`) defaults to today and lies from today to today + 7.
Day 1 of the template goes to `start_date`, day 2 to the next, and so on, each
meal at its time and type; `days` (1 to 7, default all) plans only those days.
Only a day from today to today + 7 gets drafts, and only a day without a
draft: a day that has one is left as it is, and a template day without meals
plans nothing.

Response: 200 `{"ok": true, "entries", "changes", "planned", "skipped",
"message"}`. `planned` lists the days planned; `skipped` lists `{"date",
"reason"}` with `drafts_exist` or `outside_window`; `message` names both in
words; `changes` are the undo references of the new drafts.

Errors: 400 for a bad `kind` as in `POST /api/nutrition/week-templates`; 400
for a bad date; 400 `invalid_days` for a bad `days`; 400 `draft_out_of_range` for a start outside today to today +
7; 404 `week_template_missing` "Die Vorlage „Aufbau“ gibt es
nicht.".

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
erased), `wahoo_revoke_attempted`, `wahoo_revoked` and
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
unchanged).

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

Response: 200 with `profile` (every profile field as a string).

Errors: none beyond the common ones.

### `PUT /api/profile`

Request: JSON object of profile fields; fields not sent keep their value,
unknown keys are ignored, `null` clears a field, values are trimmed to 4000
characters. Fields: `name`, `goals`, `height_cm` (50 to 250), `sex`
(`male`, `female` or empty), `birth_year` (a whole year, 1920 to 2010),
`coaching_style`, `timezone` (IANA name), `sleep_target_hours` (4 to
12), `energy_goal` (`lose`,
`hold`, `build` or empty) with `energy_goal_kcal` (whole kcal per day, 0
to 1500, required for `lose` and `build`, empty for `hold`),
`meals_training`, `meals_rest` (whole meals per day, 1 to 6) and
`snacks_training`, `snacks_rest` (0 to 4) for meal plans (#5010; empty
is not set), `meal_drafts` (`off` turns draft meals off, empty is on;
the Coach cannot set it, #5085),
`learned_everyday_checked` (`YYYY-MM-DD` the athlete took the learned
everyday term over, or empty; the Coach cannot set it, #3577) and
`preferred_source_body` (`garmin` or empty). `weight_kg` and
`body_fat_pct` are no profile fields
(#3640): Körper enters them (`/api/body/weight`, `/api/body/body-fat`,
skinfolds); a sent value is ignored and the stored one stays as data.

Response: 200 with the saved profile (every field as a string) and
`change`, the undo reference of the save (`id`, `entity_type`, `action`,
`after_hash`, and `detail` when the change has facts to show; #5024),
null when nothing changed.

Errors: 400 "Die Zeitzone muss eine gültige IANA-Zeitzone sein."; 400
"Unbekannte bevorzugte Quelle; erlaubt: garmin oder leer."; 400
"Unbekanntes Geschlecht; erlaubt: male, female oder leer."; 400 "Das
Geburtsjahr muss zwischen 1920 und 2010 liegen."; 400 "Die Größe muss
zwischen 50 und 250 cm liegen.", "Das Schlafziel muss zwischen 4 und 12
Stunden liegen."; 400 `invalid_meal_count` for a count outside its range.

### `GET /api/providers/connections`

Request: no body.

Response: 200 with `providers`, an object keyed by provider id
(`intervals`, `garmin`, `wahoo`) whose values hold
`status`, `checked_at` and `guidance`. `status` is `not_configured`,
`unchecked`, `checking`, `unknown` or the result of the last check in
this process (`success`, `auth_failed`, `rate_limited`, `unavailable`,
`scope_missing`, `unsupported`, `misconfigured`, `busy`); `guidance` is
a German recovery hint only for `auth_failed`, else an empty string.

Errors: none beyond the common ones.

### `POST /api/providers/{provider}/check`

Request: path `provider` (`intervals`, `garmin` or `wahoo`);
JSON object body, which is ignored (send `{}`).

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

### `PUT /api/settings/credentials`

Request: JSON object whose keys are credential fields and whose values are
strings (stored after trimming, at most 4096 characters, no control
characters) or `null` / a blank string (clears the value stored in the app,
so the environment value applies again). Fields: `intervals_api_key`,
`garmin_personal_api_key`, `wahoo_client_secret`, `yazio_password`,
`intervals_athlete_id`, `wahoo_client_id`,
`garmin_personal_api_key_expires` (`YYYY-MM-DD`; changing the key without
it clears the stored date), `garmin_email`, `yazio_email`. Fields not
sent keep their value; the whole submission is validated before anything
is written. Setting (not clearing) `wahoo_client_id` or
`wahoo_client_secret` also needs `app_password`, the APP_PASSWORD entered
again; it is checked in constant time before anything is written, rate
limited to 10 attempts per 15 minutes and client address, and never
stored. Saving or clearing `garmin_personal_api_key` or `garmin_email`
also resets a paused Garmin capability.

Response: 200 with the credential status, never a secret value: `fields`
(per field `source` `db`, `env` or `none`, `configured`, and `value` for
`intervals_athlete_id`, `wahoo_client_id` and
`garmin_personal_api_key_expires` only), `garmin_connected`,
`garmin_connection_source`, `intervals_configured`, `wahoo_configured`,
`yazio_configured` and `garmin_connection` (`connected`, `source`,
`mfa_pending`). `garmin_email` and `yazio_email` are reported as configured
only.

Errors: 403 "Das App-Passwort fehlt oder ist falsch. Es wurde nichts
geändert." when `app_password` is missing or wrong for a field above; 400
"Unbekanntes Zugangsdatenfeld."; 400 "Ungültiger Wert für {field}." for a
non-string value, an over-long one or one with control characters; 400
"Ungültiges Ablaufdatum."; 400 "Die Kalenderadresse muss eine HTTPS-URL ohne
Zugangsdaten sein." (also for a local host or a bad port).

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

### `GET /api/state/events`

Request: query `since` (last seen event id: ASCII digits, at most 19;
default 0).

Response: 200 `text/event-stream`, kept open until the client or its
session ends. It sends the retained events after `since` as SSE events
named `provider`, `job`, `planning` or `sync` (each with `id:`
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
id (case-insensitive, `garmin`); `type` is optional (default `refresh`)
and one of `refresh`, `historical_backfill` or `wellness_backfill`.
Without `payload`, the top-level `days` and `reason` fields are
used as the payload. The payload fields are validated per provider and
job type; a refresh takes `days` (`-1` or 1 up to 90), `reason` and
`end_date`.

Response: 202 with the queued job (as `GET /api/sync/jobs/{id}`),
requested by `user`.

Errors: 400 `invalid_job_request` with the validation text, for example
"Unsupported provider.", "Unsupported job type.", "Job payload must be an
object." or "Der Job enthält nicht unterstützte Felder."; 409
`not_configured` with Garmin's setup message.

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
