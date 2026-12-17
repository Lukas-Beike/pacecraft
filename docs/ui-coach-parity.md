# UI and MCP parity

Every action the athlete can take works directly in the UI (athlete decision,
#3949). The app has no in-app Coach (#4404); coaching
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
| Profile | Read the profile | Mehr › Profil `GET /api/profile` | `read_profile`, `read_coach_context` | — | both | |
| Profile | Edit profile fields, time zone, preferred source | Mehr › Profil `PUT /api/profile` | `update_profile` | receipt, undo | both | |
| Profile | Set the energy goal | Ernährung › Körper "Energieziel" `PUT /api/profile` | `update_profile` (`energy_goal`, `energy_goal_kcal`) | receipt, undo | both | |
| Profile | Set meals and snacks per day (#5010) | Ernährung › Körper "Mahlzeiten pro Tag" `PUT /api/profile` | `update_profile` (`meals_training`, `snacks_training`, `meals_rest`, `snacks_rest`) | receipt, undo | both | |
| Profile | Turn draft meals off or on (#5085) | Ernährung › Körper "Mahlzeitenvorschläge" `PUT /api/profile` | — (read in `read_profile`; drafts off refuses new drafts and the plan and shopping packs say so) | receipt, undo | UI by rule | |
| History | Undo a change | receipt "Rückgängig" `POST /api/change-history/undo`, `POST /api/change-history/undo-turn`, `POST /api/change-history/undo-batch` | `undo_training_change` | bound preview, confirmation; over MCP only an own change or an own tracked MCP turn that created no record | both | |
| History | Read the change history | Mehr › Betrieb "Verlauf der Änderungen" `GET /api/change-history` | `list_change_history` | — | both | |
| Nutrition | Read the diary day, week and energy | Ernährung `GET /api/nutrition/day`, `GET /api/nutrition/week`, `GET /api/body/energy` | `read_nutrition` | — | both | |
| Nutrition | Take a draft meal of a meal plan over as eaten (#4932) | Tagebuch draft "Gegessen" `POST /api/nutrition/entry/confirm` | `update_nutrition_entry` (`eaten`) | receipt, undo | both | |
| Nutrition | Plan a draft meal for today to today + 7 (#4978) | Tagebuch "+ Entwurf" `POST /api/nutrition/entry`, `POST /api/nutrition/templates/log` (`planned`) | `save_nutrition_entry`, `log_nutrition_template` (`planned`) | receipt, undo | both | |
| Nutrition | Copy the chosen eaten meals of a past day as drafts (#5004) | Tagebuch "Tag kopieren" `POST /api/nutrition/entry/relog` (`ids`, `planned`) | `copy_meals_as_drafts` | receipt, undo | both | |
| Nutrition | Save the last 7 eaten days as a week template (#5004) | Tagebuch "Wochenvorlagen" `POST /api/nutrition/week-templates` (`replace` to overwrite) | `save_week_template` | receipt, no undo | both | |
| Nutrition | Plan a week template as drafts from a day (#5004) | Tagebuch "Wochenvorlagen" "Ab heute / Ab morgen planen" `POST /api/nutrition/week-templates/apply` | `apply_week_template` | receipt, undo | both | |
| Nutrition | Sum a draft day against its targets (#4932, #4978) | Tagebuch "Tag mit Plan" `GET /api/nutrition/day` (`plan`) | `check_meal_plan` | stores nothing | both | |
| Nutrition | Log a saved product as a meal | Produkt dialog `POST /api/nutrition/entry` | `save_nutrition_entry` | receipt, undo | both | |
| Nutrition | Log a composed meal from several foods, with an estimated component ("Schätzung hinzufügen": name, kcal, macros, "Mengen nur geschätzt") | Produkte "Mahlzeit zusammenstellen" `POST /api/nutrition/entry` (`estimate` component, `estimate_uncertain`) | `save_nutrition_entry` | receipt, undo | both | |
| Nutrition | Add a saved product to a meal | Tagebuch card `POST /api/nutrition/entry/add-product` | `update_nutrition_entry` (`components`) | receipt, undo | both | |
| Nutrition | Remove, resize, swap or add a meal component | Tagebuch card pencil `GET /api/nutrition/entry/components`, `POST /api/nutrition/entry/components` (`add`, #4270) | `update_nutrition_entry` (`components`, all of the meal's components with the new one) | receipt, undo | both | |
| Nutrition | Change a meal's date, time or type | Tagebuch card pencil `POST /api/nutrition/entry/components` (`meal`) | `update_nutrition_entry` | receipt, undo | both | |
| Nutrition | Mark a meal as estimated | Tagebuch card `POST /api/nutrition/entry/estimate` | `update_nutrition_entry` (`estimate_uncertain`) | receipt, undo | both | |
| Nutrition | Link a session-slot entry to a Garmin activity or to none | Tagebuch card "Einheit ändern" `POST /api/nutrition/entry/session` | `update_nutrition_entry` (`session_id`) | receipt, undo | both | |
| Nutrition | Delete a meal | Tagebuch card `POST /api/nutrition/entry/delete` | `delete_nutrition_entry` | delete confirmation, undo | both | |
| Nutrition | Create, edit or delete a saved meal | Produkte "Gespeicherte Mahlzeiten" `GET /api/nutrition/templates`, `POST /api/nutrition/templates`, `POST /api/nutrition/templates/from-entry`, `POST /api/nutrition/templates/delete` | `save_nutrition_template`, `delete_nutrition_template` | receipt, undo | both | |
| Nutrition | Race fuelling plan (read the race week, save the plan) | Verpflegung "Rennwoche" `GET /api/nutrition/race-week`, `POST /api/nutrition/race-plan` | `read_nutrition` (`race`), `save_race_fuelling_plan` | receipt, undo | both | |
| Nutrition | Log a saved meal | Produkte "Eintragen" `POST /api/nutrition/templates/log` | `log_nutrition_template` | receipt, undo | both | |
| Nutrition | Delete a race fuelling plan | Verpflegung "Rennwoche" editor `POST /api/nutrition/race-plan/delete` | — | delete confirmation, undo | UI only | |
| Nutrition | Check a row of the shopping list of the draft meals off or open (#4933; the list itself is read over MCP in the `read_context_pack` task `shopping`) | Tagebuch "Einkaufsliste" `GET /api/nutrition/shopping`, `PUT /api/nutrition/shopping/check` | — | repeatable, waits in the outbox offline | UI only | |
| Nutrition | Mark the gut tolerance of a fuelled session | Verpflegung "Verpflegung lange Einheiten" "Eintragen"/"Ändern" `GET /api/nutrition/session-fuelling`, `POST /api/nutrition/session-tolerance` | `read_nutrition` (`sessions`), `save_session_tolerance` | receipt, undo | both | |
| Nutrition | Record that a saved pot was cooked today (#5000; the remainders are read over MCP in the `read_context_pack` task `plan`) | Produkte "Eintragen" of a pot, "Heute gekocht" `GET /api/nutrition/pot-cook`, `POST /api/nutrition/pot-cook` | `save_pot_cook` | receipt, undo | both | |
| Nutrition | Mark a diary day as complete or not to be counted, or clear the mark | Tagebuch "Zählt für dein Modell" choice `GET /api/body/energy`, `PUT /api/nutrition/day-mark` | `read_nutrition` (`day_status`), `set_diary_day_mark` | receipt, undo | both | |
| Products | Search foods and products | Produkte `GET /api/nutrition/products`, `POST /api/nutrition/products/lookup` | `lookup_food`, `calculate_food_nutrition` | — | both | |
| Products | Save a confirmed product | Produkte `POST /api/nutrition/products` | `save_nutrition_product` | receipt | both | |
| Products | Edit a product (own or stored database product: nutrients, portion and package size) or fill its missing values one by one | Produkte `PUT /api/nutrition/products` | `save_nutrition_product`, `list_incomplete_nutrition_products` | receipt, undo | both | |
| Products | Fill missing product values in bulk | Produkte `PUT /api/nutrition/products`, one product at a time | `fill_nutrition_product_gaps` | receipt, undo; over MCP two or more products in a call, or a second one in the open MCP turn, fill as one bulk | both | |
| Products | Mark a product as favourite (the app route also a database food a search returned, stored first; the tool never fetches) | Produkte `POST /api/nutrition/products/favorite` | `manage_nutrition_products` (`favorite`) | receipt (no undo: the flag is no history record) | both | |
| Products | Mark a product or stored database food "nicht vorschlagen" (#4993; the plan pack names it in `not_suggested`) | Produkte, the ⊘ on the product card, `POST /api/nutrition/products/not-suggest` | — | receipt, undo | UI only | |
| Products | Set an own product's Lebensmittelgruppe (#4993; "automatisch" clears it; the plan pack reads it) | Produkte, the "Lebensmittelgruppe" select in the product form, `POST /api/nutrition/products` (`food_group`) | — (the MCP product schema has no `food_group`) | receipt, undo | UI only | |
| Nutrition | Mark a saved meal as favourite or "nicht vorschlagen" (#4993; the plan pack carries both) | Produkte "Gespeicherte Mahlzeiten", the star and the ⊘ on the card, `POST /api/nutrition/templates/favorite`, `POST /api/nutrition/templates/not-suggest` | — | receipt, undo | UI only | |
| Products | Archive a product | Produkte `POST /api/nutrition/products/archive` | `manage_nutrition_products` (`archive`) | delete confirmation (over MCP it stays in the UI) | both | |
| Products | Clean up unused products | Produkte `GET /api/nutrition/products/cleanup`, `POST /api/nutrition/products/cleanup` | `manage_nutrition_products` (`cleanup_preview`, `cleanup`) | preview, confirmed delete and bulk request, undo (over MCP they stay in the UI) | both | |
| Products | Correct the past meals of an edited product (athlete, 2026-12-12, #4926) | Produkte `GET /api/nutrition/products/reprice`, `POST /api/nutrition/products/reprice` | — | preview, separate dialog, confirmed request, receipt with one undo; each changed day goes to Intervals.icu through the diary's change path | UI only | |
| Products | Forget a food-database entry | Produkte `POST /api/nutrition/products/database/delete` | `manage_nutrition_products` (`forget`) | delete confirmation (over MCP it stays in the UI) | both | |
| Products | Re-check products online | Produkte `POST /api/nutrition/products/database/refresh`, `POST /api/nutrition/products/refresh-all` | — | receipt | UI only | |
| Body | Save or change weight | Körper `PUT /api/body/weight` | `save_body_entry` (`weight`) | receipt; writes Garmin and Wahoo | both | |
| Body | Save or change body fat | Körper `PUT /api/body/body-fat` | `save_body_entry` (`body_fat`) | receipt; writes Garmin | both | |
| Body | Remove weight or body fat | Körper `PUT /api/body/weight/remove`, `PUT /api/body/body-fat/remove` | — | confirmation | UI only | |
| Body | Save a skinfold measurement | Körper `PUT /api/body/skinfolds` | `save_skinfolds` | receipt; writes Garmin | both | |
| Body | Remove a skinfold measurement | Körper `PUT /api/body/skinfolds/remove` | — | delete confirmation | UI only | |
| Syncs | Refresh Garmin and the nutrition data | Sync buttons `POST /api/garmin/sync`, `POST /api/nutrition/refresh` | `start_provider_refresh` | — | both | |
| Syncs | Queue a Garmin sync job | Sync button `POST /api/sync/jobs` | `start_provider_refresh` | — | both | |
| Syncs | Read sync state and job results | Status strip `GET /api/sync/status`, `GET /api/sync/jobs/{id}` | `get_sync_job` | over MCP only at "Schreibend" and only the jobs an MCP call queued | both | |
| Syncs | Start a full Garmin resync | Anbindungen `POST /api/garmin/full-resync` | — | confirmation; `start_provider_refresh` never runs it over MCP | UI by rule | |
| Syncs | Check a provider connection | Anbindungen `POST /api/providers/{provider}/check`, `POST /api/nutrition/yazio/check` | — | read-only | UI only | |
| Settings | Switch a notification type on or off | App `POST /api/push/preferences` | — | athlete decision #3960 | UI by rule | |
| Settings | Save or clear provider credentials | Anbindungen `PUT /api/settings/credentials` | — | secrets stay server-side | UI by rule | |
| Settings | Create, list or revoke MCP credentials | Anbindungen › MCP `POST /api/settings/mcp`, `POST /api/settings/mcp/{id}/revoke` | — | APP_PASSWORD re-entry; the token is shown once | UI by rule | |
| Settings | Connect or disconnect Garmin | Anbindungen `POST /api/garmin/login`, `POST /api/garmin/login/mfa`, `POST /api/garmin/disconnect` | — | credentials | UI by rule | |
| Settings | Connect or disconnect Wahoo | Anbindungen `POST /api/wahoo/connect`, `POST /api/wahoo/disconnect` | — | OAuth | UI by rule | |
| Privacy | Download or restore a backup | Datenschutz `GET /api/privacy/backup`, `POST /api/privacy/restore` | — | backup contents never reach the Coach | UI by rule | |
| Privacy | Download the privacy export | Datenschutz `GET /api/privacy/export` | — | — | UI by rule | |
| Privacy | Delete the local athlete data | Datenschutz `POST /api/privacy/delete` | — | typed confirmation | UI by rule | |
| Notifications | Turn notifications on or off on this device | App `POST /api/push/key`, `POST /api/push/subscribe`, `POST /api/push/unsubscribe` | — | device permission | UI by rule | |

## Outside the matrix

The tools of the removed chat that no MCP scope offered are deleted (#4404): the
dialogue mechanics, the web search and the tools whose function the athlete
uses in the app (rows with `—` in the tool column).

Write routes that are no athlete action on data: `POST /api/login`,
`POST /api/logout`, `POST /api/diagnostics/delete`, `POST /api/logs/delete`.

Training, plans, competitions, check-ins, equipment and the calendar left
Fuelcraft with #4866; they live in Intervals.icu.
