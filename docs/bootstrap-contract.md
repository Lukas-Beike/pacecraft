# Bootstrap contract

`GET /api/bootstrap` (session required, query ignored) returns the start data
of the PWA in one read-only database snapshot. The field table between the
markers is generated from a real call on an empty database by
`python tests/test_server_database.py --write ServerDatabaseTests.test_bootstrap_contract_is_current`;
a test fails when it is out of date. The producing code is
`backend/http_api/bootstrap_state.py:PublicBootstrapService.read`.

- The start data carries the profile, the provider and credential state, the sync state and `state_versions`. The body history, the nutrition views and the energy card are read by their own routes (`docs/api-routes.md`), not carried in the start data.

## Version markers

`state_versions` holds one string per browser area; the client reloads an area
when its marker changes. Each marker is built from local durable state
(`backend/http_api/state_versions.py:StateVersionService.versions`):

- `performance`: the last Garmin and Wahoo sync times and the observation count
  (the body history and daily health).
- `garmin`: the last Garmin sync time.
- `profile`: the first 16 hex characters of the SHA-256 of the sorted profile
  JSON.

## Fields

<!-- BEGIN GENERATED BOOTSTRAP -->
| Field | Type | Fields or note |
| --- | --- | --- |
| `app` | object | `name`, `version` |
| `configured` | object | `intervals` |
| `credentials` | object | `fields`, `garmin_connected`, `garmin_connection`, `garmin_connection_source`, `intervals_configured`, `wahoo_configured`, `yazio_configured` |
| `diagnostic_capture` | object | `active`, `bytes`, `entries`, `maximum_age_days`, `maximum_bytes`, `maximum_entries`, `maximum_entry_bytes` |
| `garmin` | object | `available`, `configured`, `last_error`, `last_sync_at`, `pagination`, `source`, `source_freshness` |
| `garmin_sync` | object | `running`, `status` |
| `intervals` | object | `configured` |
| `profile` | object | `birth_year`, `body_fat_pct`, `coaching_style`, `energy_goal`, `energy_goal_kcal`, `goals`, `height_cm`, `learned_everyday_checked`, `meal_drafts`, `meals_rest`, `meals_training`, `name`, `preferred_source_body`, `sex`, `sleep_target_hours`, `snacks_rest`, `snacks_training`, `timezone`, `weight_kg` |
| `provider_freshness` | list |  |
| `provider_ids` | object | `garmin`, `intervals`, `wahoo` |
| `provider_labels` | object | `garmin`, `intervals`, `wahoo` |
| `provider_resync` | object | `garmin` |
| `state_versions` | object | `garmin`, `performance`, `profile` |
| `sync` | object | `body_push`, `finished_at`, `jobs`, `last_error`, `message`, `operation_id`, `phase`, `progress`, `running`, `started_at`, `status` |
| `sync_settings` | object | `garmin_days` |
| `wahoo` | object | `configured`, `connected`, `connected_at`, `scope` |

`state_versions` markers: `garmin`, `performance`, `profile`.
<!-- END GENERATED BOOTSTRAP -->
