# UI and MCP parity

Every action the athlete can take works directly in the UI (athlete decision,
#3949). The in-app Coach is off since 2.2.48 and goes in 2.3.0 (#4404); coaching
runs in the athlete's own client over MCP, so this matrix is keyed on the MCP
surface: each athlete-facing action with its UI place and route, its tool, the
guard that applies and the issue that closes an open gap. `—` marks a missing
side.

Parity values: `both` (the UI and an MCP-scoped tool); `UI only` (no tool, or
only a tool without an MCP scope); `UI by rule` (the client must not do it:
credentials, logins, backups, purges and device permissions stay in the UI, and
so do the settings the athlete kept there on #3960); `MCP only` and `neither`
are gaps: no function may be reachable only over MCP.

Guards stay as they are on both sides: tool writes keep the server-side impact
gate (receipt, whole-turn undo when every write is tracked, a confirmed request
in its own domain for deletes, archives and bulk changes, a named Intervals.icu
or Garmin sync); UI writes keep their confirmations and receipts; nothing writes
remotely without an explicit action. A gap is closed with the same backend use
case on both sides, so the guards match.

`tests/test_api_routes_doc.py` keeps this file honest: every tool spec and every
athlete write route appears here, every named tool and route exists, every UI
cell names its route, every parity value is one of the five above and matches
the two columns keyed on the tools' MCP scopes, a `both` row names only tools
MCP offers (#4600), and only the gaps the test
lists as waiting for the athlete's decision may stay open, each with its issue.
A new MCP tool without a UI row fails the test. No hand-kept count: every PR
that added a row conflicted on it (#4092).

## Matrix

| Domain | Action | UI | MCP | Guard | Parity | Gap |
| --- | --- | --- | --- | --- | --- | --- |
| Profile | Read profile and competitions | Mehr › Profil `GET /api/profile` | `read_profile`, `read_coach_context` | — | both | |
| Profile | Edit profile fields, time zone, weather location, preferred sources | Mehr › Profil `PUT /api/profile` | `update_profile` | receipt, undo | both | |
| Profile | Set the energy goal | Analyse › Körper "Energieziel" `PUT /api/profile` | `update_profile` (`energy_goal`, `energy_goal_kcal`) | receipt | both | |
| Zones | Read zones and thresholds | Profil › Zonen & Schwellen `GET /api/zones` | `read_coach_context` | — | both | |
| Zones | Save a local zone configuration | Zonen & Schwellen `PUT /api/zones` | `save_zones` (`save`) | receipt, undo | both | |
| Zones | Remove a local zone configuration | Zonen & Schwellen `PUT /api/zones/remove` | `delete_zones` | delete confirmation, undo | UI only | |
| Zones | Adopt the first-threshold estimate | Zonen & Schwellen `POST /api/profile/first-threshold/adopt` | `save_zones` (`adopt_first_threshold`) | receipt, undo; replacing a measured value needs a confirmed request (over MCP it stays in the UI) | both | |
| Zones | Adopt an LT2 estimate | Zonen & Schwellen `POST /api/zones/lt2/adopt` | `save_zones` (`adopt_lt2`) | receipt, undo; replacing an entered value needs a confirmed request (over MCP it stays in the UI) | both | |
| Zones | Read the LT1 and LT2 estimates of a window of 6, 8 or 12 weeks (#4518) | Zonen & Schwellen "Aus Einheiten schätzen" `GET /api/thresholds/estimates` | `read_threshold_estimates` | read-only | both | |
| Zones | Change LT1 and LT2 of a sport and take kept zones over (#4524) | Zonen & Schwellen, with the profile save `PUT /api/profile` (`thresholds`); "Übernehmen" `POST /api/thresholds/zones` | `update_profile` (`thresholds`; "Übernehmen" stays in the UI, #4525) | receipt, one batch undo (over MCP the turn's) | both | |
| Competitions | Create or change a competition | Kalender › Wettkampf `PUT /api/competitions` | `save_competition`, `list_competitions` | receipt, undo | both | |
| Competitions | Delete a competition | Kalender › Wettkampf `PUT /api/competitions/remove` | `delete_competition` | delete confirmation | both | |
| Competitions | Send competitions to Intervals.icu | Kalender › Wettkampf `POST /api/intervals/competitions/send` | `sync_competitions` | named sync | both | |
| Planning | Read planned units and the planning view | Kalender `GET /api/plan` | `list_planned_workouts`, `read_training_state` | — | both | |
| Planning | Create a planned unit | Bibliothek "+ Einheit" `POST /api/library`, then "Einplanen" `POST /api/library/{id}/schedule` | `apply_training_patch` (`workouts`) | receipt, undo, plan checks | both | |
| Planning | Change a planned unit's content | Kalender card "Bearbeiten" `POST /api/planned-units/{id}/update` | `apply_training_patch` (`update`) | receipt, undo, plan checks | both | |
| Planning | Move a planned unit to another day | Kalender card `POST /api/planned-units/{id}/date` | `apply_training_patch` (`update` with `date`) | receipt, undo | both | |
| Planning | Delete a planned unit | Kalender card `POST /api/planned-units/{id}/delete` | `apply_training_patch` (`delete`) | delete confirmation | both | |
| Planning | Archive or restore a planned unit (`POST /api/planned-units/{id}/archive` stays for the tool on purpose: the athlete chose "only Löschen with Rückgängig" for dated units on 2026-11-27, and archived planned units have no UI list; a UI list or dropping the archive over MCP is the athlete's decision G1) | — | `apply_training_patch` (`archive`, `restore`) | confirmed request, undo | MCP only | #4404 |
| Planning | Set a planned unit's focus | Kalender card `POST /api/planned-units/{id}/focus` | `apply_training_patch` (`session_focus`, `strength_intensity`) | receipt | both | |
| Planning | Choose a strength exercise's Garmin exercise | Kalender card `POST /api/planned-units/{id}/garmin-exercise` | `apply_training_patch` (`garmin_exercise`) | receipt | both | |
| Planning | Read multi-week training plans | Kalender › Pläne `GET /api/plan` | `list_training_plans` | — | both | |
| Planning | Create a multi-week training plan | Kalender › Pläne "+ Plan" `POST /api/training-plans`, its units in the unit editor | `stage_training_plan`, `commit_training_plan` | receipt, plan checks | both | |
| Planning | Approve or discard a staged plan draft | Kalender › Pläne card "Entwurf" `GET /api/training-plans/drafts`, "Übernehmen" `POST /api/training-plans/drafts/{id}/approve`, "Verwerfen" `POST /api/training-plans/drafts/{id}/discard` | `commit_training_plan` | receipt, plan checks, undo | both | |
| Planning | Replace a period of the plan | Kalender › Pläne "Zeitraum ersetzen" `POST /api/training-plans/{id}/replace`, receipt "Rückgängig" `POST /api/change-history/undo-batch` | `replace_training_plan` | confirmation, receipt, plan checks, undo | both | |
| Planning | Change, archive or delete a training plan | Kalender › Pläne `POST /api/training-plans/{id}/update`, `POST /api/training-plans/{id}/delete` | `update_training_plan` | confirmed request, undo | both | |
| Planning | Preview and apply an adaptive replan | Kalender card "Plananpassung" shows the stored preview, "Plan prüfen" or "Neu prüfen" `POST /api/planning/replan/preview`, "Übernehmen" `POST /api/planning/replan/apply` | `preview_adaptive_replan`, `apply_adaptive_replan` | approved preview, undo | both | |
| Planning | Send an illness pause to Intervals.icu with the replan | Kalender card "Plananpassung" of an illness pause, switch "Auch an Intervals.icu senden" (off by default) before "Übernehmen" `POST /api/planning/replan/apply` with `sync_illness_to_intervals` | `apply_adaptive_replan` (`sync_illness_to_intervals`) | the named sync after the local apply committed, receipt names the days sent | both | |
| Planning | Read the week review and training report | Analyse `GET /api/analysis/week-review` | `get_training_report` | — | both | |
| Planning | Read the block review (4, 8, 12 weeks or since the last test) | Analyse › Belastung "Rückblick" `GET /api/analysis/block-review` | `get_training_report` (`block_review`) | — | both | |
| History | Undo a change | receipt "Rückgängig" `POST /api/change-history/undo`, `POST /api/change-history/undo-turn`, `POST /api/change-history/undo-batch` | `undo_training_change` | bound preview, confirmation; over MCP only an own change (never a creation) or an own tracked MCP turn that created no record, apply with the preview's `confirm` | both | |
| History | Read the change history | Mehr › Betrieb "Verlauf der Änderungen" `GET /api/change-history` | `list_change_history` | — | both | |
| Library | List library workouts | Bibliothek `GET /api/library` | `list_workout_library` | — | both | |
| Library | Create a library workout | Bibliothek "+ Einheit" `POST /api/library` | `manage_training_templates` (`create`) | receipt, undo | both | |
| Library | Edit a library workout | Bibliothek "Bearbeiten" `POST /api/library/{id}/update` | `manage_training_templates` (`update`) | receipt, undo | both | |
| Library | Schedule a library workout on a day | Bibliothek "Einplanen" with the optional plan `POST /api/library/{id}/schedule` | `apply_workout_library_plan` | plan checks, receipt, undo | both | |
| Library | Archive a library workout | Bibliothek "Archivieren" `POST /api/library/{id}/archive` | `manage_training_templates` (`archive`) | confirmation | both | |
| Library | Restore an archived library workout | Bibliothek › Archiviert `GET /api/library` (`archived=1`), "Wiederherstellen" `POST /api/library/{id}/restore` | `manage_training_templates` (`restore`) | receipt, undo | both | |
| Library | Delete a library workout | Bibliothek › Archiviert "Löschen" (red, final) `POST /api/library/{id}/delete` | `manage_training_templates` (`delete`) | confirmed request, undo | both | |
| Activities | Read sessions and session details | Kalender `GET /api/activities`, `GET /api/activities/{id}` | `list_recent_activities`, `get_activity_details` | — | both | |
| Activities | Read the session report (Befunde) | Kalender › Session details "Befunde" `GET /api/activities/{id}` (`session_report`, #4606) | `get_activity_details` | same computation as the tool | both | |
| Activities | Read analyses, trends and records | Analyse › Laufen "Pace bei Puls" and recurring sessions `GET /api/analysis/trends`, Analyse `GET /api/analysis/power-profiles` | `get_training_report` | — | both | |
| Activities | Save or edit activity feedback and purpose | Session details `POST /api/activities/{id}/feedback` | `save_activity_feedback` | receipt, undo | both | |
| Activities | Clear activity feedback | Session details `POST /api/activities/{id}/feedback` | `delete_activity_feedback` | receipt, undo | UI only | |
| Activities | Confirm a session bundle | Session details `POST /api/activities/{id}/session` | `confirm_activity_session` | receipt, undo | both | |
| Activities | Split or merge a session bundle | Session details `POST /api/activities/{id}/session` | `split_activity_session`, `merge_activity_sessions` | receipt, undo | both | |
| Activities | Delete a session bundle | Session details `POST /api/activities/{id}/session` (`delete`) | `delete_activity_session` | delete confirmation, undo | UI only | |
| Activities | Rename a recognised route | Session details `POST /api/routes/rename` | `rename_activity_route` | receipt (no undo: the route index is no history record) | both | |
| Equipment | Read equipment, usage, rules and sensors | Mehr › Ausrüstung `GET /api/analysis/training-records` | `read_training_records` | — | both | |
| Equipment | Create, edit or retire equipment | Mehr › Ausrüstung `POST /api/equipment` | `save_equipment` | receipt, undo; retiring needs a confirmed request (over MCP it stays in the UI) | both | |
| Equipment | Record maintenance | Mehr › Ausrüstung `POST /api/equipment/maintenance` | `log_equipment_maintenance` | receipt, undo | both | |
| Equipment | Assign equipment to a session | Session details `POST /api/equipment/assignment` | `assign_activity_equipment` | receipt, undo | both | |
| Equipment | Assign equipment to a planned unit | Kalender card `GET /api/equipment/planned`, `POST /api/equipment/assignment` | `assign_activity_equipment` (`planned_unit_id`) | receipt, undo | both | |
| Equipment | Set a default equipment rule | Mehr › Ausrüstung `POST /api/equipment/rules` | `set_equipment_rule` (`set`) | receipt, undo | UI only | |
| Equipment | Apply a rule to earlier sessions | Mehr › Ausrüstung `GET /api/equipment/rules/preview`, `POST /api/equipment/rules/apply` | `set_equipment_rule` (`preview`, `apply`) | preview count, confirmed bulk request | UI only | |
| Nutrition | Read the diary day, week and energy | Ernährung `GET /api/nutrition/day`, `GET /api/nutrition/week`, `GET /api/body/energy` | `read_nutrition` | — | both | |
| Nutrition | Read a long run or ride's fuelling advice, for a performed one against the intake logged around it (G3 in #4404, #4607) | Kalender card "Verpflegung" `GET /api/nutrition/session-fuelling` (`sport`, `duration_s` for the advice, `session_id` for the intake) | `read_nutrition` (`session_intake`), `get_activity_details` (`fuelling_advice`) | — | both | |
| Nutrition | Log a saved product as a meal | Produkt dialog `POST /api/nutrition/entry` | `save_nutrition_entry` | receipt, undo | both | |
| Nutrition | Log a composed meal from several foods, with an estimated component ("Schätzung hinzufügen": name, kcal, macros, "Mengen nur geschätzt") | Produkte "Mahlzeit zusammenstellen" `POST /api/nutrition/entry` (`estimate` component, `estimate_uncertain`) | `save_nutrition_entry` | receipt, undo | both | |
| Nutrition | Add a saved product to a meal | Tagebuch card `POST /api/nutrition/entry/add-product` | `update_nutrition_entry` (`components`) | receipt, undo | both | |
| Nutrition | Remove, resize, swap or add a meal component | Tagebuch card pencil `GET /api/nutrition/entry/components`, `POST /api/nutrition/entry/components` (`add`, #4270) | `update_nutrition_entry` (`components`, all of the meal's components with the new one) | receipt, undo | both | |
| Nutrition | Change a meal's date, time or type | Tagebuch card pencil `POST /api/nutrition/entry/components` (`meal`) | `update_nutrition_entry` | receipt, undo | both | |
| Nutrition | Mark a meal as estimated | Tagebuch card `POST /api/nutrition/entry/estimate` | `update_nutrition_entry` (`estimate_uncertain`) | receipt, undo | both | |
| Nutrition | Attach a session meal to its session | Tagebuch card `POST /api/nutrition/entry/session` | `update_nutrition_entry` (`session_id`) | receipt | both | |
| Nutrition | Delete a meal | Tagebuch card `POST /api/nutrition/entry/delete` | `delete_nutrition_entry` | delete confirmation, undo | both | |
| Nutrition | Create, edit or delete a saved meal | Produkte "Gespeicherte Mahlzeiten" `GET /api/nutrition/templates`, `POST /api/nutrition/templates`, `POST /api/nutrition/templates/from-entry`, `POST /api/nutrition/templates/delete` | `save_nutrition_template`, `delete_nutrition_template` | receipt, undo | both | |
| Nutrition | Log a saved meal | Produkte "Eintragen" `POST /api/nutrition/templates/log` | `log_nutrition_template` | receipt, undo | both | |
| Products | Search foods and products | Produkte `GET /api/nutrition/products`, `POST /api/nutrition/products/lookup` | `lookup_food`, `calculate_food_nutrition` | — | both | |
| Products | Save a confirmed product, also from a label photo (the photo only with `IN_APP_COACH=on`, G13 in #4404) | Produkte `POST /api/nutrition/products`, `POST /api/nutrition/products/extract` | `save_nutrition_product` | receipt | both | |
| Products | Edit a product (own or stored database product: nutrients, portion and package size) or fill its missing values one by one | Produkte `PUT /api/nutrition/products` | `save_nutrition_product`, `list_incomplete_nutrition_products` | receipt, undo | both | |
| Products | Fill missing product values in bulk | Produkte `PUT /api/nutrition/products`, one product at a time | `fill_nutrition_product_gaps` | receipt, undo; over MCP two or more products in a call, or a second one in the open MCP turn, fill as one capped bulk | both | |
| Products | Fill missing product values from a web search | Produkte `PUT /api/nutrition/products`, one product at a time | `search_web_for_product_values` | only with `IN_APP_COACH=on` (G12 in #4404) | UI only | |
| Products | Mark a product as favourite | Produkte `POST /api/nutrition/products/favorite` | `manage_nutrition_products` (`favorite`) | receipt (no undo: the flag is no history record) | both | |
| Products | Archive a product | Produkte `POST /api/nutrition/products/archive` | `manage_nutrition_products` (`archive`) | delete confirmation (over MCP it stays in the UI) | both | |
| Products | Clean up unused products | Produkte `GET /api/nutrition/products/cleanup`, `POST /api/nutrition/products/cleanup` | `manage_nutrition_products` (`cleanup_preview`, `cleanup`) | preview, confirmed delete and bulk request, undo (over MCP they stay in the UI) | both | |
| Products | Forget a food-database entry | Produkte `POST /api/nutrition/products/database/delete` | `manage_nutrition_products` (`forget`) | delete confirmation (over MCP it stays in the UI) | both | |
| Products | Re-check products online | Produkte `POST /api/nutrition/products/database/refresh`, `POST /api/nutrition/products/refresh-all` | `refresh_nutrition_products` | receipt | UI only | |
| Body | Save or change weight | Körper `PUT /api/body/weight` | `save_body_entry` (`weight`) | receipt; writes Garmin and Wahoo | both | |
| Body | Save or change body fat | Körper `PUT /api/body/body-fat` | `save_body_entry` (`body_fat`) | receipt; writes Garmin | both | |
| Body | Remove weight or body fat | Körper `PUT /api/body/weight/remove`, `PUT /api/body/body-fat/remove` | `delete_body_entry` | confirmation | UI only | |
| Body | Save a skinfold measurement | Körper `PUT /api/body/skinfolds` | `save_skinfolds` | receipt; writes Garmin | both | |
| Body | Remove a skinfold measurement | Körper `PUT /api/body/skinfolds/remove` | `delete_skinfolds` | delete confirmation | UI only | |
| Check-ins | Enter or correct the daily check-in | Kalender today "Check-in" `GET /api/checkins`, `POST /api/checkins` | `save_checkin` | receipt, undo | both | |
| Check-ins | Report illness or wellness from the infection hint | Kalender day `POST /api/infection-hint/ill`, `POST /api/infection-hint/well` | `save_checkin` | receipt, undo | both | |
| Calendar | Classify an external calendar event | Kalender "Einordnen" `POST /api/external-calendar/decisions` | `classify_calendar_event` | receipt (no undo: a decision is no history record); removing a decision (`impact` null) and a series decision stay in the UI | both | |
| Syncs | Refresh calendars, Garmin, Wahoo and weather | Sync buttons `POST /api/external-calendar/sync`, `POST /api/garmin/sync`, `POST /api/wahoo/sync`, `POST /api/weather/sync`, `POST /api/analysis/refresh`, `POST /api/nutrition/refresh` | `start_provider_refresh` | — | both | |
| Syncs | Read sync state and job results | Status strip `GET /api/sync/status`, `GET /api/sync/jobs/{id}` | `get_sync_job` | over MCP only at "Schreibend" and only the jobs an MCP call queued | both | |
| Syncs | Send planned units to Intervals.icu or Garmin | Kalender week sync `POST /api/sync/jobs` (`plan_push`) | `start_intervals_plan_sync`, `push_strength_to_garmin` (`push`) | named sync | both | |
| Syncs | Remove the app's own Garmin workouts of a unit | Kalender card "…" menu "Aus Garmin entfernen" `POST /api/sync/jobs` (`plan_push` with `remove`) | `push_strength_to_garmin` (`remove`) | Garmin removal card | both | |
| Syncs | Resolve a training sync conflict | Kalender › Wettkämpfe card `POST /api/competitions/{id}/resolve`; a failed job runs again from its sync button | `resolve_training_sync_conflict` | confirmation for taking the remote values | UI only | |
| Syncs | Start a full Garmin or Wahoo resync | Anbindungen `POST /api/garmin/full-resync`, `POST /api/wahoo/full-resync` | — | confirmation; the in-app Coach: the athlete's own request naming the provider; `start_provider_refresh` never runs it over MCP | UI by rule | |
| Syncs | Check a provider connection | Anbindungen `POST /api/providers/{provider}/check`, `POST /api/nutrition/yazio/check` | `check_provider_connection` | read-only | UI only | |
| Syncs | Switch the automatic metric export | Anbindungen `POST /api/metric-export/automatic` | — | consent per field; athlete decision #3960 | UI by rule | |
| Settings | Select model, thinking level and service tier | Coach & Modell `PUT /api/settings/model`, `PUT /api/settings/thinking-level`, `PUT /api/settings/service-tier` | — | athlete decision #3960; in-app Coach only (409 while it is off), goes in 2.3.0 | UI by rule | |
| Settings | Switch the automatic Coach turns | Mehr › App `PUT /api/settings/automatic-turns` | — | athlete decision #4274; in-app Coach only (409 while it is off), goes in 2.3.0 | UI by rule | |
| Settings | Switch a notification type on or off | App `POST /api/push/preferences` | — | athlete decision #3960 | UI by rule | |
| Settings | Turn GPS-track storage on or off | Datenschutz `POST /api/privacy/gps` | — | athlete decision #3960 | UI by rule | |
| Settings | Reset the Coach conversation | Coach & Modell `POST /api/chat/reset` | — | confirmation; athlete decision #3960; in-app Coach only (409 while it is off), goes in 2.3.0 | UI by rule | |
| Settings | Save or clear provider credentials | Anbindungen `PUT /api/settings/credentials` | — | secrets stay server-side | UI by rule | |
| Settings | Create, list or revoke MCP credentials | Anbindungen › MCP `POST /api/settings/mcp`, `POST /api/settings/mcp/{id}/revoke` | — | APP_PASSWORD re-entry; the token is shown once | UI by rule | |
| Settings | Connect or disconnect Garmin | Anbindungen `POST /api/garmin/login`, `POST /api/garmin/login/mfa`, `POST /api/garmin/disconnect` | — | credentials | UI by rule | |
| Settings | Check and clean up the app's own Garmin workouts (#4456) | Anbindungen `POST /api/garmin/own-workouts/check`, `POST /api/garmin/own-workouts/cleanup`, `POST /api/garmin/own-workouts/cancel` | — | remote deletes on an explicit confirmation | UI by rule | |
| Settings | Connect or disconnect Wahoo | Anbindungen `POST /api/wahoo/connect`, `POST /api/wahoo/disconnect` | — | OAuth | UI by rule | |
| Privacy | Download or restore a backup | Datenschutz `GET /api/privacy/backup`, `POST /api/privacy/restore` | — | backup contents never reach the Coach | UI by rule | |
| Privacy | Download the privacy export | Datenschutz `GET /api/privacy/export` | — | — | UI by rule | |
| Privacy | Delete the local athlete data | Datenschutz `POST /api/privacy/delete` | — | typed confirmation | UI by rule | |
| Privacy | Delete stored GPS tracks | Datenschutz `POST /api/privacy/gps/delete` | — | typed confirmation | UI by rule | |
| Notifications | Turn notifications on or off on this device | App `POST /api/push/key`, `POST /api/push/subscribe`, `POST /api/push/unsubscribe` | — | device permission | UI by rule | |

## Outside the matrix

Coach dialogue mechanics, not athlete actions on data (they go in 2.3.0):
`clarify_coach_request`, `cancel_coach_request`. The spec
`apply_training_changes` is the change schema behind the training patch tool,
not a tool of its own.

Write routes that are no athlete action on data: `POST /api/login`,
`POST /api/logout`, `POST /api/chat/stream`, `POST /api/chat/cancel`,
`POST /api/coach/actions/confirm`, `POST /api/coach/actions/cancel`,
`POST /api/coach/actions/execute`, `POST /api/diagnostics/delete`,
`POST /api/logs/delete`, `POST /api/zones/threshold-offers/dismiss`.

G-14 in #3936 added interim "Dem Coach sagen" hints on the screens with a Coach-only action; the last one, on the empty nutrition diary, was removed at the athlete's request (#4265). The UI path of each former Coach-only function is inventoried as G1–G24 in #4404.
