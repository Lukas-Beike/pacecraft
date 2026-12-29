# provider-connections Specification

## Purpose

Record the implemented connection surfaces, authentication lifecycle, safe status, and transport boundaries of the supported providers: Garmin Connect (data source and body-value write target), Wahoo (connection and profile weight write only), Intervals.icu (read-only calendar) and the optional food sources Yazio and Open Food Facts.

## Requirements

### Requirement: Supported connection surface
The system SHALL expose each provider according to its provider table entry and distinguish provider availability, configuration and an athlete connection where these are separate states. A recording-origin label such as Wahoo, Garmin, Strava, Zwift, manual or upload SHALL not by itself create a direct provider connection.

#### Scenario: Unconnected Wahoo configuration
- **WHEN** Wahoo client settings exist but the athlete has not connected an account
- **THEN** status distinguishes configured from connected and the weight write is ineligible.

#### Scenario: Relayed activity
- **WHEN** a Garmin Connect activity names a Wahoo or Zwift manufacturer
- **THEN** its provenance records that recording origin while transport and connection ownership remain Garmin.

Detailed contract: The current registry contains no direct Polar, COROS, Suunto, or Strava OAuth adapter.

### Requirement: Intervals server configuration and requests
The system SHALL keep the Intervals API key and athlete identifier in server-side configuration (`INTERVALS_API_KEY`, `INTERVALS_ATHLETE_ID`, or the credentials stored in the app), construct the authenticated transport there, URL-encode provider identifiers, and reject an unconfigured read before any remote access. Intervals.icu is a read-only calendar for the energy model (athlete decision F2, #4866): the system SHALL NOT read its activities or wellness history, and SHALL NOT write to it.

#### Scenario: Missing Intervals key
- **WHEN** the calendar read or the connection check runs without configured access
- **THEN** the window is empty or a safe configuration error is returned before remote access.

#### Scenario: Read-only
- **WHEN** Intervals credentials are configured
- **THEN** only the calendar events of the window today to today plus 8 days and the explicit connection check (one athlete-endpoint request) reach Intervals.icu.

#### Scenario: Endpoint table
- **WHEN** a provider call is added, removed or changed
- **THEN** docs/provider-endpoints.md, the normative table of every outbound provider call with method and path, kind, caller, timeout, retry and error mapping, changes in the same pull request.

Evidence: `backend/providers/intervals_client.py:IntervalsClient`, `backend/config.py`; `tests/test_intervals_client.py`, `tests/test_provider_intervals.py`.

### Requirement: Intervals.icu request contract
The system SHALL call Intervals.icu only at `https://intervals.icu/api/v1`, with basic authentication (user `API_KEY`, password the stored key), and only with GET requests. Collection reads SHALL page with `limit` 500 and an offset, read at most 100 pages, and fail on a page that is no list of objects or that repeats an earlier non-empty page.

#### Scenario: Calendar window
- **WHEN** the energy model needs planned sessions
- **THEN** `GET /athlete/{id}/events` is read for the local days today to today plus 8 and mapped read-only; the connection check reads the athlete (`GET /athlete/{id}`). No activity path and no wellness range is called.

Detailed contract: the call table belongs to the provider endpoint reference, not to this capability.

Evidence: `backend/providers/intervals_client.py:IntervalsClient.list_events_window`; `tests/test_intervals_client.py`.

### Requirement: Stored provider credentials
The system SHALL store provider credentials from `PUT /api/settings/credentials` in the encrypted database for a fixed set of fields, let a non-empty stored value override the environment value, let a blank or `null` value remove only the stored one, validate the whole submission before writing, and apply changes without a restart. The fields, limits and errors are the contract of `docs/api-routes.md`.

#### Scenario: Validation before any write
- **WHEN** the body is no object, names an unknown field, or a value is no string, is longer than 4096 characters, holds a control character, is an unsafe base URL or, for the key expiry, no ISO date
- **THEN** the answer is 400 and nothing is stored.

#### Scenario: Clearing
- **WHEN** a field is `null` or blank
- **THEN** only the value stored in the app is removed and the environment value applies again.

#### Scenario: Answer
- **WHEN** a write succeeds
- **THEN** the answer is the credential status: per field its `source` (`db`, `env`, `none`) and `configured`, a `value` only for the base URLs, the athlete id, the Wahoo client id and the key expiry, and the Garmin connection; no secret, e-mail address or submitted value is returned and the write is not recorded in the change history.

#### Scenario: Applies without a restart
- **WHEN** Intervals.icu or Garmin credentials are saved or removed
- **THEN** the next job of that provider uses the live values, because its job owner is built per job.

Evidence: `backend/provider_credentials.py:validated_changes`, `backend/provider_credentials.py:CREDENTIAL_FIELDS`, `backend/provider_credentials.py:ProviderCredentialService.update`, `backend/provider_credentials.py:credential_status`, `backend/http_api/credentials_put.py:CredentialsPutRoutes`, `backend/sync/executor.py:PerJobOwner`; `tests/test_provider_credentials.py`, `tests/test_sync_live_credentials.py:test_builds_a_fresh_owner_for_every_job`.

### Requirement: Password re-entry for redirecting credentials
Setting, not clearing, `wahoo_client_id` or `wahoo_client_secret` SHALL require the APP_PASSWORD again in the body field `app_password`, compared in constant time before anything is written and never stored. A session alone SHALL NOT replace the Wahoo application. The retired model provider fields (`openai_*`, `anthropic_*`) are refused with HTTP 400 as unknown fields.

#### Scenario: Wrong or missing password
- **WHEN** the password is absent or wrong
- **THEN** the answer is 403 "Das App-Passwort fehlt oder ist falsch. Es wurde nichts geändert." and no field of the submission is stored.

#### Scenario: Too many attempts
- **WHEN** a client address makes more than 10 re-entries in 900 seconds
- **THEN** the answer is 429 `rate_limited` with the seconds to wait, the limit of the authentication capability.

Evidence: `backend/provider_credentials.py:requires_password`, `backend/provider_credentials.py:REAUTH_FIELDS`, `backend/http_api/credentials_put.py:CredentialsPutRoutes`, `backend/http_api/auth.py:SessionAuthService.require_password`; `tests/test_provider_credentials.py`, `tests/test_http_post_maintenance_reauth.py`, `e2e/credential-password.spec.js`.

### Requirement: Garmin login and MFA
The system SHALL support authenticated Garmin login with an optional MFA continuation, bounded text/code validation, an expiring pending MFA slot, and a bounded rejection count. A newer login, a disconnect, or the local data purge SHALL supersede the old generation so an in-flight old login cannot store a connection later. Provider errors SHALL be mapped to safe application errors rather than exposing SDK messages or login values.

#### Scenario: MFA required
- **WHEN** Garmin requires MFA after a valid login request
- **THEN** the PWA receives `mfa_required` and a later valid continuation stores the connection only if the same pending generation remains current.

#### Scenario: Superseded login result arrives
- **WHEN** a slow login returns after a disconnect or the local data purge
- **THEN** its result is rejected instead of silently reconnecting the athlete.

#### Scenario: Fifth wrong code
- **WHEN** a wrong code is submitted for a pending login
- **THEN** the answer is 422 and the login stays pending, except the fifth wrong code, which discards it and answers 409 "Zu viele falsche MFA-Codes. Bitte die Garmin-Anmeldung neu starten."

#### Scenario: Cancel in the PWA
- **WHEN** the athlete chooses "Abbrechen" on the code step
- **THEN** only the form returns to the login step; no route cancels the server slot, so the pending login stays until a newer login, a disconnect or the purge replaces it, or it expires after 10 minutes.

Detailed contract: one pending MFA login exists at a time and expires 600 seconds after the challenge; `email` and `password` are non-blank strings of at most 512 characters, the MFA `code` has 4 to 10 digits, and the password is never stored. The answers and their German texts are the contract of `docs/api-routes.md`.

Evidence: `backend/sync/garmin_login.py:GarminLoginService.login`, `backend/sync/garmin_login.py:GarminLoginService.submit_mfa`, `backend/sync/garmin_login.py:GarminLoginService.cancel`, `backend/sync/garmin_login.py:MFA_TTL_SECONDS`, `backend/sync/garmin_login.py:MAX_MFA_ATTEMPTS`; `tests/test_garmin_login.py:test_mfa_wrong_code_keeps_slot_then_correct_code_connects`, `tests/test_garmin_login.py:test_disconnect_during_login_discards_the_result`, `tests/test_sync_garmin_service.py:test_reader_mfa_and_cancellation_keep_collection_from_running`.

### Requirement: Garmin connection storage and safe status
The system SHALL use the Garmin token-store owner for encrypted-database token persistence and supported configured-file compatibility, keep login/token contents server-side, and expose only connected/source/MFA-pending metadata. Remote reads SHALL persist updated token state through their cleanup path even if collection fails. Disconnect SHALL discard pending login and clear the owned connection state.

#### Scenario: SDK tokens rotate during a failed read
- **WHEN** Garmin authentication succeeds but the following provider collection raises
- **THEN** cleanup still preserves updated token state without returning token material in public status.

#### Scenario: Optional SDK absent
- **WHEN** the optional Garmin client is unavailable, or none of a login configuration, a supported token store and a Personal API key is present
- **THEN** Garmin is reported unavailable or unconfigured and no data collection is attempted.

#### Scenario: Login sources
- **WHEN** the sync needs the Garmin login
- **THEN** it uses the login stored in the encrypted database, else a preserved legacy token file, else the environment e-mail and password; the reported source is `db`, `file`, `env` or `none`, and only `db` and `file` count as connected.

#### Scenario: One-time import and refresh
- **WHEN** a sync logged in from the legacy file or received refreshed login data
- **THEN** the data is written to the database only while the stored login is still the one the sync started with, so a disconnect, purge or new login during the sync is never undone; the file stays in place.

#### Scenario: After disconnect
- **WHEN** the athlete disconnected Garmin
- **THEN** the stored login is deleted and neither the legacy file nor the environment e-mail and password are used until a new login in the app, so Garmin counts as configured only through a Personal API key.

Evidence: `backend/sync/garmin_login.py:GarminTokenStore`, `backend/sync/garmin_login.py:GarminTokenStore.write_back`, `backend/sync/garmin_service.py:_garmin_sync_configured`, `backend/sync/garmin_login.py:GarminLoginService.status`, `backend/sync/garmin_service.py:GarminRemoteReader`, `tests/test_garmin_login.py:test_login_success_stores_tokens_without_password`, `tests/test_garmin_login.py:test_disconnect_clears_tokens_and_blocks_legacy_file`.

### Requirement: Garmin Personal API key and SDK fallback
The system SHALL read the Garmin activity list, daily summaries and weigh-ins through the official Personal API whenever a key is configured, else through the unofficial SDK login; with a key the SDK is never logged in for a read. The key is a server-side credential that the provider settings may also store. Public status SHALL expose only whether a key is set, its entered expiry date and a state, never the key.

#### Scenario: Key without SDK login
- **WHEN** a Personal API key is configured and no SDK login is connected
- **THEN** the activity list, the daily summaries and the weigh-ins sync without an SDK login.

#### Scenario: Key never logs the SDK in
- **WHEN** a key is configured
- **THEN** a refresh reads only through the key and never logs the SDK in; the SDK login serves the body writes and, resumed from stored tokens only (never an e-mail and password login), the Intervals.icu mirror's read-only SDK core (#5132), and a failed or missing login there ends in the push's or the mirror's own outcome, not in a refresh failure.

#### Scenario: One token for the process
- **WHEN** several jobs read through the Personal API with the same key
- **THEN** they share one client and one token exchange, and a changed key builds a new client.

#### Scenario: Key check answers
- **WHEN** the key exchange is refused with 401 or 403, or gives no usable answer
- **THEN** the check fails with 401 `personal_key_rejected` "Der Garmin-Personal-API-Schlüssel wurde abgelehnt." or with 502 "Garmin Personal API nicht erreichbar."

#### Scenario: Key state
- **WHEN** the athlete entered an expiry date for the key
- **THEN** the state is valid, expiring within 14 days, or expired; a missing date reads `expiry_missing`, a key Garmin refused (401 or 403 on the exchange) reads `rejected` above every expiry state, and an unreachable Garmin is no rejection.

#### Scenario: Key replaced or removed
- **WHEN** the athlete saves or removes the key
- **THEN** its stored expiry date and rejection are cleared and the environment expiry does not apply to a stored key.

Detailed contract (transport): the key is exchanged with `Authorization: ApiKey <key>` for a bearer token that is kept in memory until 600 seconds before its own expiry claim (else 24 hours) and exchanged once more after a 401. A request times out after 45 seconds and an answer above 10 MB is refused; an activity file may reach 50 MB and is a bare FIT file or the first `.fit` member of a zip, and a 404 or another format means no file. Activity lists come in pages of 20 and at most 500 pages, and sleep, daily-summary and Body Battery ranges in requests of at most 31 days. The method table belongs to the provider endpoint reference.

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/provider_credentials.py`
- `backend/providers/garmin_personal.py:fit_from_archive`
- `backend/providers/garmin_personal.py:GarminPersonalClient`
- `backend/providers/garmin_personal.py:GarminTransportClient`
- `backend/providers/garmin_personal.py:PERSONAL_METHODS`
- `backend/sync/garmin.py:GarminSyncStateService.sdk_threshold_failure`
- `backend/sync/garmin_personal_status.py:personal_key_state`
- `backend/sync/garmin_projection_service.py:GarminProjectionService._personal_api_state`
- `backend/sync/garmin_service.py:_verify_personal_key`
- `backend/sync/garmin_service.py:GarminRemoteReader._authenticated_client`
- `backend/sync/garmin_service.py:GarminRemoteReader.personal_client`
- `tests/test_garmin_personal_key_status.py:test_a_rejected_key_wins_over_every_expiry_state`
- `tests/test_garmin_personal_key_status.py:test_saving_or_removing_the_key_clears_its_expiry`
- `tests/test_garmin_personal_key_status.py:test_state_follows_the_entered_expiry_date`
- `tests/test_garmin_personal_key_status.py:test_unreachable_personal_api_is_not_a_rejection`
- `tests/test_garmin_personal_only_batches.py:test_two_personal_only_jobs_exchange_the_key_once`
- `tests/test_garmin_personal_transport.py:test_ranges_are_split_into_the_personal_api_day_limits`

### Requirement: Wahoo authorization state and callback
The system SHALL initiate Wahoo OAuth only through an authenticated, CSRF-protected action, require a credential-free HTTPS redirect URI without a fragment, and persist only a digest of one pending authorization state with a ten-minute expiry. The cross-site callback SHALL use that single-use state instead of requiring a session cookie, exchange a bounded code only after state validation, and redirect to fixed connected/error targets without echoing callback values.

#### Scenario: Successful cross-site callback
- **WHEN** the callback carries a valid unexpired state and a usable code
- **THEN** the server stores the grant and redirects to the fixed success location without exposing the state, code, or tokens.

#### Scenario: Foreign or expired callback
- **WHEN** state is foreign, expired, missing, or already consumed
- **THEN** no code exchange occurs; a foreign nonexpired state does not cancel the athlete's legitimate pending login.

Evidence: `backend/sync/wahoo_connection.py:WahooConnectionService.start_authorization`, `backend/sync/wahoo_connection.py:WahooConnectionService.complete_authorization`, `backend/http_api/wahoo.py:WahooGetRoutes`; `tests/test_wahoo_connection.py:test_state_is_single_use`, `tests/test_wahoo_connection.py:test_wrong_state_is_rejected_without_exchange_or_cancelling_login`, `tests/test_wahoo_http.py:test_connect_callback_without_session_and_status_without_tokens`.

### Requirement: Wahoo rotation and reconnection
The system SHALL keep Wahoo grants in SQLCipher-owned key/value storage, refresh before expiry using a five-minute margin, serialize refresh-token rotation, and reuse a token another caller already rotated. A rejected refresh with upstream 400, 401, or 422 SHALL remove the unusable grant and require reconnection; transient failure SHALL retain it. A freshly refreshed access token rejected again SHALL invalidate only that same grant.

#### Scenario: Concurrent unauthorized requests
- **WHEN** a Wahoo request reports a rejected old token after another caller has rotated it
- **THEN** the newer grant is reused rather than spending the old refresh token twice.

#### Scenario: Revoked versus temporary grant failure
- **WHEN** refreshing a grant is rejected as invalid or temporarily fails upstream
- **THEN** invalid grants require reconnect, while temporary failures retain local grant state for recovery.

Evidence: `backend/sync/wahoo_connection.py:WahooConnectionService.access_token`, `backend/sync/wahoo_connection.py:WahooConnectionService.refresh_access_token`, `backend/sync/wahoo_connection.py:WahooConnectionService._refresh`; `tests/test_wahoo_connection.py:test_refresh_rotates_and_persists_both_tokens`, `tests/test_wahoo_connection.py:test_rejected_refresh_requires_reconnect_and_drops_tokens`, `tests/test_wahoo_connection.py:test_transient_refresh_failure_keeps_tokens`.

### Requirement: Wahoo disconnect and granted scopes
The system SHALL expose token-free Wahoo configured/connected/scope/connected-at status, perform best-effort remote deauthorization on explicit disconnect, and always remove local tokens and pending state. Disconnect SHALL prevent an overlapping callback from restoring a grant.

#### Scenario: Provider revocation unavailable
- **WHEN** the athlete disconnects but remote deauthorization fails
- **THEN** local disconnect succeeds, reports `remote_revoked=false`, and a repeated disconnect remains safe.

#### Scenario: Reduced OAuth grant
- **WHEN** Wahoo grants `user_read` but omits `user_write`
- **THEN** the connection stays usable and the weight write reports the missing scope; the card offers "Wahoo neu verbinden".

Evidence: `backend/sync/wahoo_connection.py:connection_status`, `backend/sync/wahoo_connection.py:WahooConnectionService.disconnect`; `tests/test_wahoo_connection.py:test_disconnect_during_code_exchange_prevents_reconnect`, `tests/test_wahoo_connection.py:test_disconnect_succeeds_locally_when_remote_revoke_fails`.

### Requirement: Wahoo profile weight write
The system SHALL, after an entered weight is saved, changed or removed, set the Wahoo profile weight to the newest active entered weight in the background, only with a granted `user_write` scope, and SHALL write nothing else to Wahoo.

#### Scenario: Weight change with the write scope
- **WHEN** the newest entered weight changes and the Wahoo grant includes `user_write`
- **THEN** `PUT /v1/user` sends that weight; removing every entry, a body fat or an older day's change sends nothing.

#### Scenario: Write unavailable
- **WHEN** the grant lacks `user_write` or the write fails
- **THEN** the local save stands, the change stays pending and the next completed Garmin refresh sends the then-newest weight once; the Wahoo card offers "Wahoo neu verbinden" while the scope is missing.

Evidence: `backend/sync/wahoo_weight_push.py:WahooWeightPushService.push`; `tests/test_wahoo_weight_push.py`.

### Requirement: Wahoo transport contract
The system SHALL request the Wahoo scopes `user_read` and `user_write` (an earlier grant keeps its wider scope), send token requests form-encoded with a 20-second timeout and API requests with a bearer token and a 30-second timeout, and map every Wahoo failure to a typed error without provider text.

#### Scenario: Rejected access token
- **WHEN** Wahoo answers 401
- **THEN** the token is refreshed once and the request repeated once; a second 401 drops the grant and raises 409 `wahoo_reconnect_required`.

#### Scenario: Other failures
- **WHEN** Wahoo answers 429, 408 or 5xx, another 4xx, or an unreadable body
- **THEN** the error is 429 `wahoo_rate_limited` (with the wait Wahoo named), 503 `wahoo_unavailable`, 502 `wahoo_request_rejected` or 502 `wahoo_invalid_response`; a transport failure without an upstream status keeps its safe text under the reason `wahoo_request_failed` when it has none.

Detailed contract: the callback `state` and `code` are refused above 2048 characters and the callback always answers 302 to `/?wahoo=connected` or `/?wahoo=error`; the endpoint paths belong to the provider endpoint reference, the route answers to `docs/api-routes.md`.

Evidence: `backend/providers/wahoo_oauth.py:WAHOO_SCOPES`, `backend/providers/wahoo_oauth.py:WahooOAuthClient`, `backend/providers/wahoo_client.py:WahooClient`, `backend/providers/wahoo_client.py:_translated`, `backend/providers/wahoo_client.py:_plan_fields`, `backend/http_api/wahoo.py:WahooGetRoutes`, `tests/test_wahoo_connection.py`, `tests/test_wahoo_http.py`.

### Requirement: Credential-safe bounded transport
The system SHALL keep external credentials and callback values out of public status, ordinary diagnostics, exports and request-target logs. Provider transports SHALL reject redirects rather than forwarding authenticated requests to a redirect target.

#### Scenario: Authenticated provider redirect
- **WHEN** an upstream responds with a redirect to the same or a different origin
- **THEN** the shared transport rejects the redirect without replaying credentials at the new location.

#### Scenario: Shared limits
- **WHEN** a JSON provider request is sent without its own limits
- **THEN** it carries `Accept: application/json` and `User-Agent: Pacecraft/<version>`, times out after 45 seconds, is not retried, returns null for an empty answer, and an answer above 10,000,000 bytes is refused with 502 "Die Antwort des externen Dienstes ist zu groß."

#### Scenario: Cancelled request
- **WHEN** the caller's cancel signal is set before, during or after the request
- **THEN** the request ends with 499 `chat_cancelled` and is not counted as a provider failure.

#### Scenario: Intervals.icu rejection text
- **WHEN** Intervals.icu rejects a request with an error body
- **THEN** the message is "Intervals.icu weist die Anfrage zurück (<status>): <detail>", where the detail is the first of `error`, `error.message|detail|title` and `message|detail|title`, redacted and cut to 500 characters; any other provider error without a classified mapping gets "Anfrage an externen Dienst fehlgeschlagen (<status>).", and the status is kept as the upstream status.

Detailed contract: redaction replaces URLs, e-mail addresses, `sk-` keys and `authorization: basic|bearer` values. The public status of an upstream error is the contract of the authentication capability.

Evidence: `backend/providers/http.py:request_json`, `backend/providers/http.py:JsonHttpClient.request`, `backend/providers/http.py:redact_provider_text`, `backend/providers/http.py:error_detail`, `tests/test_provider_http.py:test_json_http_client_maps_size_invalid_network_and_client_errors`, `tests/test_provider_http.py:test_json_http_client_cancellation_and_cleanup`, `tests/test_provider_http.py:test_json_http_client_classifies_intervals_http_errors`, `backend/http_api/wahoo.py:WahooGetRoutes`; `tests/test_provider_redirects.py:test_json_transport_rejects_same_and_cross_origin_redirects`, `tests/test_wahoo_http.py:test_callback_code_and_state_never_reach_logs`.

### Requirement: Entered body values mirrored to Garmin Connect
The system SHALL write, update or delete the Garmin Connect body-composition entry of a day when the athlete saves, changes or removes an entered weight, entered body fat or skinfold measurement of that day, and SHALL write nothing for any other day or value. A failed write SHALL keep the local save and be retried after a later Garmin refresh outside Garmin's rate-limit pause.

#### Scenario: Save, change and removal
- **WHEN** an entered weight, body fat or skinfold measurement of a day is saved, changed or removed and Garmin can be written
- **THEN** one entry with the weight and the day's body fat is uploaded at the fixed local time, linked by the `samplePk` whose time, weight and body fat match, a change deletes the linked entry before the new upload, a removal deletes it, and the receipt names the outcome with undo.

#### Scenario: Failure, pause and retry
- **WHEN** Garmin fails, answers with a rate limit, or the rate-limit pause holds
- **THEN** the local value stays, the day is pending and the receipt's push line says "Garmin-Sync fehlgeschlagen – wird erneut versucht.", a later Garmin refresh retries at most five pending days of the last 30, and an upload whose answer was lost is searched for before any new upload.

#### Scenario: Write with a Personal API key
- **WHEN** a Personal API key is set, which serves every Garmin read, and an entered body value is pushed
- **THEN** the write logs the SDK in and uploads through it, the Personal API never writes, and a failed push counts in the diagnostics by error class, class names only.

#### Scenario: Body fat without a weight
- **WHEN** a body fat is entered on a day without an entered weight
- **THEN** it goes with that day's Garmin-measured weight that is not the echo of the app's own upload, and without one nothing is sent and the receipt says Garmin needs a weight on the same day.

#### Scenario: The save does not wait for the push
- **WHEN** a body value is saved, changed, removed or put back by the receipt's undo while Garmin or Wahoo is written
- **THEN** the save answers at once with the push `running`, the sync status lists the running and pending days, and the receipt shows "An Garmin und Wahoo senden…" (only the connected targets) until it reads "✓ In Garmin und Wahoo gespeichert" or the pending text; a push still running two minutes later reads "Wird im Hintergrund weiter übertragen.", and a result after the toast closed shows in a second toast. The saved, removed or restored weight or body fat shows in the body values together with the receipt before the performance re-read answers, and the re-read then replaces it with the server's version.

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/sync/garmin_body_push.py:GarminBodyPushService.push`
- `backend/sync/garmin_body_push.py:push_state`
- `backend/sync/wahoo_weight_push.py:push_state`
- `tests/test_garmin_body_push.py:test_a_save_answers_at_once_while_garmin_is_slow`
- `tests/test_garmin_body_push.py:test_a_restart_during_a_push_reads_as_pending`
- `e2e/body-push-receipt.spec.js`
- `backend/sync/garmin_body_push.py:GarminBodyPushService.retry_pending`
- `backend/sync/executor.py:GarminJobAdapter.execute`
- `tests/test_garmin_body_push.py:test_save_writes_one_entry_and_links_it`
- `tests/test_garmin_body_push.py:test_edit_updates_and_delete_removes_only_the_linked_entry`
- `tests/test_garmin_body_push.py:test_a_rate_limit_keeps_the_local_save_and_a_paced_retry_follows`
- `tests/test_garmin_body_push.py:test_an_upload_with_a_lost_answer_is_never_sent_twice`
- `tests/test_garmin_body_push.py:test_a_body_fat_goes_with_the_days_garmin_weight_else_waits`
- `tests/test_garmin_body_push.py:GarminSdkWriteSessionTests.test_a_personal_api_key_does_not_stop_the_body_write`
- `tests/test_garmin_body_push.py:test_failures_are_counted_by_error_class_never_by_text`

### Requirement: Optional Yazio configuration
The system SHALL treat Yazio as an optional read-only food source configured by server-side environment values, with the account email and password overridable from the PWA provider settings; the application client pair is a built-in constant. Stored values SHALL take precedence, clearing them SHALL restore the environment value, and Yazio SHALL be configured only when both values exist. Status SHALL report only presence and source, never a value.

#### Scenario: Stored override
- **WHEN** the athlete saves Yazio credentials in the provider settings
- **THEN** lookups use them without a restart and status reports source "db" and configured without returning any value.

#### Scenario: Incomplete configuration
- **WHEN** the email or the password is missing
- **THEN** Yazio is reported unconfigured and is never contacted.

#### Scenario: Secret handling
- **WHEN** logs, diagnostics, exports or Coach context are produced
- **THEN** Yazio credentials and tokens are absent from them.

Evidence: `backend/config.py:Config.yazio_configured`, `backend/provider_credentials.py:CREDENTIAL_FIELDS`; `tests/test_provider_credentials.py:test_yazio_needs_email_and_password_and_never_appears_in_status`, `tests/test_yazio.py`.

### Requirement: Uniform explicit provider connection checks
The system SHALL offer an explicit read-only connection check on the Intervals.icu, Garmin and Wahoo cards and present its last result in a line separate from configuration and synchronization state. A result SHALL describe the last check rather than promise current availability.

#### Scenario: Missing configuration
- **WHEN** the provider is not configured, or Wahoo or Garmin is not connected
- **THEN** the card reports not configured and a check makes no provider request.

#### Scenario: Configured but not checked
- **WHEN** the provider is configured and has not been checked for the current credentials
- **THEN** the card reports the connection as not checked and does not claim it is connected.

#### Scenario: Explicit check succeeds
- **WHEN** the athlete requests a check and the provider accepts the current credentials
- **THEN** the card reports success with the check time and no remote data is changed.

#### Scenario: Distinguishable failures
- **WHEN** a check is rejected, rate limited, unreachable, or the endpoint cannot answer the probe
- **THEN** the card shows the matching safe category with provider-specific recovery guidance and reveals no provider response, credential or token.

#### Scenario: Connection health is not sync freshness
- **WHEN** a sync succeeded earlier or later than a check
- **THEN** the sync label and the check result are shown separately and neither changes the other.

#### Scenario: Credentials change or restart
- **WHEN** the effective credentials of a provider change or the server restarts
- **THEN** an earlier result is not shown as current and a configured provider is reported as not checked.

#### Scenario: Result completes after a change
- **WHEN** credentials change while a check is in flight
- **THEN** the late result is discarded.

#### Scenario: Passive status
- **WHEN** the connections screen is loaded or polled, or unrelated settings are saved
- **THEN** it reads local state without any provider request and keeps existing results.

#### Scenario: Unauthorized check
- **WHEN** a check lacks an authenticated session or valid CSRF protection
- **THEN** it is rejected before any provider request.

#### Scenario: Garmin never logs in with credentials
- **WHEN** the Garmin check runs
- **THEN** it exchanges the Personal API key when one is configured and authenticates the SDK with stored tokens only; without a key or tokens it reports not configured, and it never uses e-mail and password.

#### Scenario: Intervals.icu check
- **WHEN** the athlete checks Intervals.icu
- **THEN** one athlete-endpoint request verifies the credentials and nothing from it is stored.

#### Scenario: Probe per provider
- **WHEN** a check runs
- **THEN** it sends one request with a 15-second timeout: Intervals.icu reads the athlete (404 means `misconfigured`), and Wahoo reads the user (a grant without `user_read` means `scope_missing` without a request).

#### Scenario: Classification
- **WHEN** the provider answers 429; 401 or 403; another 4xx except 408; or cannot be reached
- **THEN** the result is `rate_limited`, `auth_failed`, `misconfigured` or `unavailable`.

Evidence: `backend/providers/connection_checks.py`, `backend/providers/connection_check_probes.py`; `tests/test_provider_connection_checks.py`, `tests/provider-checks.test.cjs`.

### Requirement: Coach connection checks and full resync
The Coach SHALL start no connection check and no full resync; a full resync and the connection checks stay in the app (athlete decision on #3960).

#### Scenario: Connection check
- **WHEN** the athlete wants to know whether a connection works
- **THEN** no tool checks it: the check button of the card in Anbindungen does

#### Scenario: Full resync
- **WHEN** a call of `start_provider_refresh` carries `full_resync: true`
- **THEN** the write gate refuses it for every MCP credential with `full_resync_not_requested` (#3960, #4404), whatever any text says; a normal refresh passes for a Schreibend credential.

Evidence: `backend/coach/write_gate.py:_check_provider_job`; `tests/test_coach_write_gate.py`.

### Requirement: Yazio connection status and explicit check
The system SHALL present Yazio on the connections screen, distinguish missing configuration, an unchecked configuration, a successful check, and a safely classified failure, and provide an explicit authenticated connection check. Status SHALL describe the last check rather than promise current availability.

#### Scenario: Missing configuration
- **WHEN** any required Yazio credential is absent
- **THEN** the card reports not configured and a check makes no upstream request.

#### Scenario: Configured but not checked
- **WHEN** configuration is complete but has not been checked for the current credentials
- **THEN** the card reports that the connection has not been checked and does not claim it is connected.

#### Scenario: Explicit check succeeds
- **WHEN** the athlete requests a check and Yazio accepts the current authentication
- **THEN** the card reports successful authentication and the time of the check; no food or diary record is changed.

#### Scenario: Authentication or service failure
- **WHEN** a check is rejected, rate-limited, or encounters a transient or unexpected provider failure
- **THEN** the card shows a safe actionable category and does not claim success or reveal provider responses, account values, or tokens.

#### Scenario: A food lookup counts as a check
- **WHEN** a food search or product read gets an HTTP answer from Yazio with the current credentials
- **THEN** the passive status reports its outcome as the last check, `success` when Yazio accepted the login and the safe failure category otherwise, without a separate button press; a local rate limit or login pause never changes it.

#### Scenario: Credentials change or server restarts
- **WHEN** effective Yazio credentials change or the server restarts
- **THEN** an old successful result is not presented as a current verification; complete configuration is shown as unchecked.

#### Scenario: Passive status refresh
- **WHEN** the connections screen is loaded or polled
- **THEN** it reads local status without starting a Yazio network request.

#### Scenario: Unauthorized check
- **WHEN** a check request lacks an authenticated session or valid CSRF protection
- **THEN** it is rejected before contacting Yazio.

Evidence: `backend/providers/yazio.py::YazioClient.connection_status`, `backend/providers/yazio.py::YazioClient.check_connection`, `backend/http_api/nutrition.py::NutritionGetRoutes.routes`, `backend/http_api/nutrition.py::NutritionPostRoutes._check_yazio`, `public/provider-connections.js::checkYazioConnection`, `public/provider-connections.js::loadYazioStatus`; `tests/test_yazio.py::YazioConnectionTests.test_passive_status_check_and_credential_change`, `tests/test_yazio.py::YazioConnectionTests.test_check_uses_password_grant_and_restart_is_unchecked`, `tests/test_yazio.py::YazioConnectionTests.test_inflight_result_is_discarded_after_credential_replacement`, `tests/test_yazio.py::YazioConnectionTests.test_lookup_outcomes_become_the_last_check_without_a_button_press`, `tests/test_yazio_connection_routes.py`, `tests/provider-connections.test.cjs`, `e2e/yazio-connection.spec.js::@responsive Yazio shows a checked login and refreshes its local status`. The check reports `not_configured`, `unchecked`, `success`, `auth_failed`, `rate_limited` or `unavailable`.

### Requirement: Connection status in the PWA

A configured provider SHALL ask for manual attention when its error is `auth_required` or `invalid_configuration`, or its state is error, stale or partial without a retry in the future; a busy local database SHALL never count. The freshness list SHALL name each state ("Frisch", "Teilweise erfolgreich", "Veraltet, aber nutzbar", "Wird aktualisiert", "Fehler", "Noch nie geladen", "Nicht eingerichtet").

#### Scenario: Retry
- **WHEN** a configured provider is in error or stale
- **THEN** "Erneut versuchen" starts that provider's normal sync

#### Scenario: Connection check
- **WHEN** "Verbindung prüfen" is used
- **THEN** `POST /api/providers/{id}/check` runs with a 60-second deadline; while the server reports `checking` the status is read every 3 seconds, at most 200 times and only while the section is visible; a `busy` or `checking` answer keeps the earlier result

Evidence: `public/sync-status.js`, `public/provider-checks.js`; `tests/provider-checks.test.cjs`.

### Requirement: Credential and connection cards in the PWA

Each credential field SHALL state its source ("In der App gespeichert", "Server-Einstellung", "Nicht eingerichtet"), show its current value only for the Intervals.icu athlete id, the Wahoo client id and the Garmin key expiry, and offer "Entfernen" only for a value stored in the app.

#### Scenario: MCP card
- **WHEN** Anbindungen shows the "MCP" card
- **THEN** it lists each MCP credential's name, rights, creation and last use with a trash icon at the row's end (`Widerrufen: <Name>`, confirmed as "Zugang widerrufen?"), creates one with name, rights and the APP_PASSWORD, shows the new token once in the card until it closes, names why MCP is off, and lists under "Änderungen über MCP" the newest ten MCP operations and the newest 50 older undoable ones (the rest counted) with time, access names and the Coach's receipt line with "Rückgängig" (mcp-desktop-interface)

#### Scenario: Garmin login
- **WHEN** the login answers `mfa_required`, or the code step answers 409
- **THEN** the code form is shown, or the login form returns with the server message; both requests use a 55-second deadline

#### Scenario: Full resync
- **WHEN** a full resync is confirmed (for Garmin after typing the provider name)
- **THEN** the client posts `{confirm: "FULL_RESYNC"}`, reads the state every second, ends tracking after five failed reads in a row with "Der Resync-Status ist nicht erreichbar. Er läuft auf dem Server weiter.", and a page opened during a run follows it

#### Scenario: Wahoo return
- **WHEN** the page opens with `?wahoo=connected` or `?wahoo=error`
- **THEN** the outcome is announced once and removed from the address, and Anbindungen is shown unless the address names a route

#### Scenario: Garmin period
- **WHEN** "Garmin synchronisieren" is used
- **THEN** the day count of the field (-1 to 90, default 84) is sent as `days`

Evidence: `public/provider-connections.js::credentialSourceView`; `public/provider-connections.js::submitGarminLogin`; `public/provider-connections.js::submitGarminMfa`; `public/sync-actions.js::fullResync`; `public/sync-actions.js::waitForFullResync`; `public/sync-actions.js::syncGarmin`; `public/wahoo-connection.js::takeWahooReturnOutcome`. Tests: `tests/provider-connections.test.cjs::a discarded pending login returns from the MFA step to the login form`; `tests/wahoo-connection.test.cjs::a slow resync is polled, not reported as a failure, even when a single poll fails`; `e2e/wahoo-connection.spec.js::the OAuth return outcome is announced once and removed from the address`.

### Requirement: Intervals.icu writes, a day's nutrition totals and the Garmin mirror's own fields
The system SHALL refuse every non-GET request to Intervals.icu before it leaves the process with 409 `training_writes_stopped` ("Fuelcraft sendet kein Training an Intervals.icu."), except `put_nutrition_totals`, which sends the four nutrition fields of one ISO day to its wellness record (athlete decisions, 2026-12-09, #4866 and #4867), and the Garmin mirror's `create_garmin_field` and `put_garmin_wellness` (athlete decision 2026-12-22, #5132).

#### Scenario: Write attempt
- **WHEN** code calls `post`, `put` or `delete` on the Intervals.icu client, or `put_nutrition_totals` with another field, a missing field, a non-number, a negative value other than `-1` in all four fields or a day that is not an ISO date
- **THEN** the call raises the refusal and the underlying request is never made.

#### Scenario: The one write
- **WHEN** `put_nutrition_totals` is called with `kcalConsumed`, `carbohydrates`, `protein` and `fatTotal`
- **THEN** exactly one `PUT /athlete/{id}/wellness/{date}` is sent with those four fields and the day as id, and no other wellness field, event, workout or setting is ever written.

#### Scenario: A diary change
- **WHEN** a diary entry is saved, changed, deleted or restored by an undo
- **THEN** its day (an entry's old and new day) is marked pending in the same transaction, and once committed the day's totals replace the four wellness values (an emptied day, or one whose entries add up to zero in all four, sends `-1` in all four, which clears them, #5175), a failure keeps the day pending for the next housekeeping pass, a permanent rejection (4xx other than auth and rate limit) keeps it pending too but neither stops the other pending days nor is sent again with the same totals before the next local day (or a restart or a changed athlete id), and the last 7 days with entries or a link are sent once per connection; nothing is sent without an API key and athlete id.

#### Scenario: The Garmin mirror
- **WHEN** a Garmin refresh job completes with an Intervals.icu API key and athlete id and a Garmin Personal API key
- **THEN** the Garmin values of the last 3 days (the first run 14, repeated until every Personal API family was read and every wanted field created) are read from the Personal API only and, from stored SDK tokens, the read-only SDK core at most once a local day from 09:00 and later that day only for backfill days it has not asked that day (its values kept 14 days; a backfill before 09:00 stays open for it, one closing after a failed or paused SDK read leaves those SDK fields empty, and a cache without its read days reopens a closed backfill once, #5142), each call paced; nothing is read during Garmin's account-wide rate-limit pause, the SDK core waits out its capability pause, and a 429 or rejected login ends the reads, a 429 counting toward the capability pause of the SDK core or of the Personal API reads, each cleared by its own next success; a `Garmin...` field is created once (`POST /athlete/{id}/custom-item`, always `PRIVATE`, exactly type, visibility, name, description and content) after a value for it was seen and only when no custom item holds its code (the sole item of the code that is Pacecraft's own lost create, private, uncopied (a source record naming no one but the own athlete, #5151), of this athlete (exactly the id Intervals.icu reports for the configured athlete, #5146), code and content type and with the exact description, is adopted instead, #5136), and a day's values (fingerprinted with the field ids, so a field created again is filled again) go only into registered fields that are still private, uncopied and of their code and type (`PUT /athlete/{id}/wellness/{date}`); a missing value is left out, a text is a word of a fixed list or a time, an unchanged day is not sent, a failed day is retried by the housekeeping pass newest first and dropped when rejected for good or pending over 14 days, a registered field deleted in Intervals.icu whose code no item holds is created again, a restore keeps the live field registry, and no standard, nutrition or other field is written.

#### Scenario: A completed restore
- **WHEN** a database restore has completed
- **THEN** the last 7 days with entries or a link, in the replaced and in the restored diary, are marked pending against a baseline no totals match (nothing is marked without an API key and athlete id), so the next housekeeping pass writes the restored diary's totals (clearing a day it no longer holds), and no other endpoint or field is written (#4876).

Evidence: `backend/providers/intervals.py:IntervalsApiClient.put_nutrition_totals`; `backend/sync/intervals_nutrition_push.py:IntervalsNutritionPush`; `backend/sync/intervals_nutrition_push.py:IntervalsNutritionPush.resend_after_restore`; `tests/test_intervals_client.py:test_no_write_path_reaches_intervals`; `tests/test_intervals_client.py:test_the_only_intervals_writes_are_nutrition_totals_and_garmin_fields`; `tests/test_intervals_client.py:test_garmin_wellness_writes_only_registered_garmin_codes`; `tests/test_intervals_client.py:test_a_garmin_field_is_created_private_and_its_answer_checked`; `tests/test_intervals_nutrition_push.py`; `backend/sync/garmin_intervals_mirror.py:GarminIntervalsMirror`; `tests/test_garmin_intervals_mirror.py`.
