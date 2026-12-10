# Provider endpoints

The normative table of every outbound provider call. A change that adds, removes or alters a call updates this file in the same pull request. Callers are `file:symbol` paths relative to `backend/`; a use case is named where the client method is shared. Provider behaviour beyond the transport (authorization, status cards, what is stored) is in the specs under `openspec/specs/provider-connections/`.

## Common transport

- **Shared JSON client** (`providers/http.py:JsonHttpClient.request`): Intervals.icu (GET only), Wahoo (API and OAuth) and the connection-check probes. Default timeout 45 s, overridden per call (shown per row). Response body cap 10,000,000 bytes (`MAX_EXTERNAL_RESPONSE_BYTES`). Redirects are refused (`urlopen` with `_RejectProviderRedirects`), so credentials never follow a redirect. The transport never retries.
- **Own transports** with the same redirect refusal: Garmin Personal API (`providers/garmin_personal.py:GarminPersonalClient._open`), Yazio and Open Food Facts (`request_json`, observed through `providers/observed_opener.py`). The Garmin SDK (`garminconnect`) does its own HTTP; the app sets no timeout on it.
- **Error mapping of the shared client** ("shared" in the tables). `{label}` is `Garmin` or `Intervals.icu` and `Der externe Dienst` for every other service.

| Failure | Public status, reason | Message |
| --- | --- | --- |
| HTTP error from the provider | 401/403 502 `upstream_auth`; 404 502 `upstream_not_found`; 429 429 `upstream_rate_limited`; 408 and 5xx 503 `upstream_unavailable`; other 502 `upstream_rejected` (`errors.py:upstream_public_status`); internal reason `provider_http_error` | `Anfrage an externen Dienst fehlgeschlagen ({code}).`; Intervals.icu with a readable error body: `Intervals.icu weist die Anfrage zurück ({code}): {detail}` |
| Network error or timeout | 502 `provider_network_error` | `{label} ist nicht erreichbar.` |
| Unreadable answer or other exception | 502 `provider_client_error` | `Die Antwort von {label} konnte nicht verarbeitet werden.` |
| Answer over the body cap | 502 | `Die Antwort des externen Dienstes ist zu groß.` |
| Cancelled by the caller | 499 `chat_cancelled` | `Die Coach-Anfrage wurde abgebrochen.` |

- **Personal API pacing**: Garmin publishes no request rate. At least one second lies between two requests of the Personal key (`providers/garmin_personal.py:REQUEST_INTERVAL_SECONDS`, our conservative choice after other clients met throttling within minutes and no `Retry-After`); the ranges stay within the per-request caps (daily summaries 31 days, weigh-ins 365) (#4765).
- **SDK and Personal API calls** run inside `providers/http.py:external_call`: any non-`AppError` becomes 502 `provider_client_error` with the original as cause. Three failures in a row of one capability class (404, unsupported) pause that Garmin source for 24 hours (`sync/garmin.py:GARMIN_CAPABILITY_FAILURE_LIMIT`); other failures never count. A rate limit (429) pauses the source at once, as Garmin limits the account: 15 minutes after the first, then an hour, 3 hours, 12 hours and 24 hours (the cap) for each further failure in a row (`providers/garmin_capability.py:RATE_LIMIT_BACKOFF_SECONDS`), so a refresh pressed meanwhile reads nothing from it and says so with the next attempt (#4735); the wellness backfill keeps its own count.
- **Job-level retry** is the only backoff (`sync/jobs.py`, `sync/job_outcomes.py:record_failure`, constants in `server.py`): at most 3 attempts (`SYNC_JOB_MAX_ATTEMPTS`), delay 900 s x 2^(attempt-1) capped at 21,600 s, raised to a provider-named `Retry-After` (also capped). Only the classes `network_error`, `database_busy`, `timeout`, `provider_unavailable`, `rate_limited`, `temporary_error` and `process_interrupted` are retried; `auth_required` and `invalid_configuration` never are (`sync/refresh.py:ProviderRefreshTracker.error_code`). Scheduled refresh history backs off the same way (`sync/refresh.py:retry_at`, exponent capped at 2^5). A call outside a job (an HTTP request, a connection check, a login) is not retried.
- **Cancel**: a `cancel_event` passed to the shared client aborts the request and reads with 499; SDK and Personal calls check it between calls only.

## Intervals.icu

Intervals.icu is a read-only calendar for the energy model (athlete decisions F2 and F4, #4866) and receives one write, a diary day's nutrition totals (athlete decision 2026-12-09, #4867). The app never reads activities or wellness history from it. `providers/intervals_client.py:IntervalsClient` refuses every other non-GET request with 409 `training_writes_stopped` before it leaves the process (`tests/test_intervals_client.py:test_no_write_path_reaches_intervals`, `test_the_only_intervals_write_is_one_days_nutrition_totals`). Its only calls are:

- the calendar events of today to today plus 8 days (row I1), read by the energy model's background refresh;
- the explicit connection check (row I2);
- the day's nutrition totals (row I3).

Base `https://intervals.icu/api/v1`, Basic auth user `API_KEY`, paths with `{id}` = `INTERVALS_ATHLETE_ID`. The mapping of events (WORKOUT to a planned unit, RACE_A, RACE_B and RACE_C to competition days, every other event ignored, only the name kept as plain text) is `providers/intervals_calendar.py:map_events`.

| # | Method and path | Kind | Purpose | Caller | Error mapping |
| --- | --- | --- | --- | --- | --- |
| I1 | `GET /athlete/{id}/events?oldest&newest` (paged, 500 per page, at most 100 pages) | read | Planned workouts and RACE A/B/C entries of the window today to today plus 8 days; one background refresh when the kept copy is 15 minutes old or older than the last Garmin refresh, a failure keeps the last good copy as stale | `list_events_window` <- `nutrition/training_calendar.py:IntervalsCalendar` | shared |
| I2 | `GET /athlete/{id}` | check | Explicit connection check; the answer is discarded | `providers/connection_check_probes.py:_intervals_check` <- `ProviderConnectionChecks.check` | a 404 is 400 `configuration_invalid` (misconfigured); else shared |
| I3 | `PUT /athlete/{id}/wellness/{date}` with `{id, kcalConsumed, carbohydrates, protein, fatTotal}` only | write | The diary day's kcal consumed and carbohydrates, protein and fat in grams; replaces the day's four values, so a resend is harmless, and an emptied day is written as zeros. Marked pending inside the diary change, sent after its commit; the five-minute housekeeping retries pending days (5 per tick) and, once, backfills the last 7 days with entries. No meal and no other wellness field; nothing is sent without API key and athlete id | `put_nutrition_totals` <- `sync/intervals_nutrition_push.py:IntervalsNutritionPush` | shared; a failure keeps the day pending and counts by error class |

## Garmin Personal API

Official read-only API, base `https://personal.connectapi.garmin.com`. Used whenever a Personal API key is configured, for the methods in `providers/garmin_personal.py:PERSONAL_METHODS` (the activity list, the daily summaries, one day's summary and the weigh-ins); without a key the same method names go to the SDK (see the SDK section). All rows: timeout 45 s, body cap 10,000,000 bytes, `Authorization: Bearer <token>`. Retry: one fresh token exchange after a 401, nothing else. HTTP errors become `ProviderHTTPError` with category `rate_limited` (429, carries `Retry-After`), `authentication` (401, 403) or `http`; the body is never read. Through `external_call` they reach the caller as the 502 `provider_client_error` of the common table (`Die Antwort von Garmin konnte nicht verarbeitet werden.`). Windowed reads split into inclusive windows of 31 days.

| # | Method and path | Kind | Purpose | Caller | Error mapping |
| --- | --- | --- | --- | --- | --- |
| P1 | `POST /personalapitoken-service/personal-api/personal-api-key/token`, `Authorization: ApiKey <key>`, empty body | read (token exchange) | Key to bearer token, valid 24 h, renewed 600 s early; also the Garmin connection check | `GarminPersonalClient._bearer`, `verify_key` <- `sync/garmin_service.py:_verify_personal_key` <- `GarminRemoteReader.check_stored_login` | 401/403: 401 `personal_key_rejected` `Der Garmin-Personal-API-Schlüssel wurde abgelehnt.`; otherwise 502 `Garmin Personal API nicht erreichbar.` |
| P2 | `GET /activitylist-service/activities/search/activities?startDate&endDate&activityType&sortOrder&start&limit=20` | read | Activity list (the `garmin_activities` feed), paged, at most 500 pages | `get_activities_by_date` <- `providers/garmin.py:_collect_activities` | common |
| P3 | `GET /activitylist-service/activities/search/activities?startDate&endDate&start=0&limit=20` | read | Newest activity ids, one page, to spot a new activity | `newest_activity_ids` <- `sync/garmin_change_check.py:GarminChangeCheck._read` (unwrapped: the check backs off itself, factor up to 8) | raw `ProviderHTTPError` |
| P10 | `GET /usersummary-service/v2/dailysummaries?startDate&endDate` | read | Daily summaries | `get_daily_summaries` <- `providers/garmin.py:_collect_daily_summaries_window`, `fetch_targeted_nutrition`, `garmin_wellness_history.py` | common |
| P11 | `GET /usersummary-service/usersummary/daily?calendarDate` | read | One day, for rows without resting energy and uncovered days | `get_user_summary` <- `providers/garmin.py:_with_resting_energy`, `_collect_daily_stats_day` | common |
| P15 | `GET /weight-service/weight/range/{start}/{end}?includeAll=true` | read | Weigh-ins, last 90 days | `get_weigh_ins` <- `providers/garmin.py:_collect_weight`, `fetch_targeted_nutrition`, `garmin_wellness_history.py` | common |

Personal-only batches (history walk, change check) never log the SDK in. A rejected key (401/403 on P1) reads as `rejected` in the card.

## Garmin SDK

Unofficial `garminconnect`, call shapes of the version pinned in `requirements.txt`. Used for the login, the explicit body writes and, without a Personal API key, the read methods of the Personal API. A method absent from the installed client is an unsupported capability, never guessed. All rows: no timeout set by the app, no retry by the app; refreshed tokens are written back after every run, whatever its outcome (an authentication failure keeps the old tokens). Capability failures: [Common transport](#common-transport).

| # | SDK call | Kind | Purpose | Caller | Error mapping |
| --- | --- | --- | --- | --- | --- |
| S1 | `Garmin(email, password, return_on_mfa=True).login(tokenstore)` | read (login) | Stored tokens; else the configured token file; else configured credentials unless disconnected | `providers/garmin.py:authenticate_client` <- `sync/garmin_service.py:GarminRemoteReader._authenticated_client` | with a Personal key a failed login or MFA only drops the SDK families and keeps the reason for the card; otherwise 401 `reconnect_required`, MFA 409 or the shared mapping |
| S2 | same, `login(tokenstore)` with stored tokens only | check | Explicit Garmin connection check | `GarminRemoteReader.check_stored_login` | 401 `reconnect_required`: `Garmin ist nicht angemeldet.`, `Garmin-Anmeldung fehlgeschlagen.` |
| S3 | `login("{}")` with e-mail and password | read (login) | Athlete-started login | `sync/garmin_login.py:GarminLoginService.login` | 422 `Garmin-Anmeldung fehlgeschlagen. Bitte E-Mail und Passwort prüfen.`; 502 `Garmin ist derzeit nicht erreichbar. Bitte später erneut versuchen.` |
| S4 | `resume_login(None, code)` | read (login) | MFA code of a pending login | `GarminLoginService.submit_mfa` | 422 `Der MFA-Code ist ungültig. Bitte erneut eingeben.`; 409 `Zu viele falsche MFA-Codes. Bitte die Garmin-Anmeldung neu starten.` |
| S16 | `add_body_composition(timestamp, weight, percent_fat)`, `get_daily_weigh_ins(day)`, `delete_weigh_in(samplePk, day)` | write | An entered weight or body fat saved, changed or removed in the app (#3403): one entry per day at local 12:00, read back and linked by its `samplePk` only when time, weight and body fat match; a change deletes the linked entry and uploads anew, a removal deletes it; a save does not wait: the push runs in the background and the sync status follows it (#4267); pending days retry after each Garmin refresh, not during the rate-limit pause | `sync/garmin_body_push.py:GarminBodyPushService.push`, `retry_pending` | `sent`, `removed`, `unchanged`, `pending`, `needs_weight`, `off`, `running`; no message |

Without a Personal API key the SDK also serves the P2, P10, P11 and P15 methods under the same names, with the same callers.

## Wahoo

API base `https://api.wahooligan.com`, Bearer token from the connection use case (`sync/wahoo_connection.py:WahooConnectionService`). API rows use `providers/wahoo_client.py:WahooClient` with timeout 30 s; OAuth rows use `providers/wahoo_oauth.py:WahooOAuthClient` with 20 s. Retry: on a 401 one forced token refresh and one retry; a second 401 drops the grant. Error mapping of the API rows (`WahooClient._translated`): second 401 or rejected refresh 409 `wahoo_reconnect_required` `Die Wahoo-Verbindung ist abgelaufen. Bitte Wahoo neu verbinden.`; 429 429 `wahoo_rate_limited` `Wahoo begrenzt die Anfragen vorübergehend.`; 408 and 5xx 503 `wahoo_unavailable` `Wahoo ist vorübergehend nicht erreichbar.`; other 502 `wahoo_request_rejected` `Wahoo hat die Anfrage abgelehnt.`; wrong shape 502 `wahoo_invalid_response` `Wahoo hat eine ungültige Antwort gesendet.`; network failures keep the shared 502 `provider_network_error`.

| # | Method and path | Kind | Purpose | Caller | Timeout | Retry | Error mapping |
| --- | --- | --- | --- | --- | --- | --- | --- |
| W1 | `GET /oauth/authorize` (browser redirect, the server sends no request) | read (authorization) | Start the authorization | `WahooOAuthClient.authorize_url` <- `WahooConnectionService.start_authorization` | none | none | none |
| W2 | `POST /oauth/token` form (code exchange) | read (token) | Tokens from the callback code | `WahooOAuthClient.exchange_code` <- `WahooConnectionService.complete_authorization` | 20 s | none | `wahoo_invalid_token_response` `Wahoo hat eine unvollständige Anmeldeantwort gesendet.`; else shared |
| W3 | `POST /oauth/token` form (refresh) | read (token) | Rotate the tokens five minutes before expiry or after a 401 | `WahooOAuthClient.refresh` <- `WahooConnectionService._refresh` | 20 s | none | upstream 400, 401, 422: grant dropped, 409 `wahoo_reconnect_required`; transient failures keep the grant |
| W4 | `DELETE /v1/permissions` | write (revoke) | Best-effort deauthorization on explicit disconnect | `WahooOAuthClient.deauthorize` <- `WahooConnectionService.disconnect` | 20 s | none | any failure ignored, `remote_revoked=false` |
| W6 | `GET /v1/user` | read | Profile (scope `user_read`); the Wahoo connection check | `WahooClient.user` <- `providers/connection_check_probes.py:build_probes` | 30 s | 401 refresh | API mapping; check without scope: `Berechtigung fehlt.` (`check_scope_missing`) |
| W6a | `PUT /v1/user` form `user[weight]` (kg) | write | An entered weight saved, changed or removed in the app sets the profile weight to the newest entered weight left (#3559); scope `user_write`, without it nothing is written and the change waits; runs in the background after the save; a failed write retries once after the next completed Garmin refresh | `sync/wahoo_weight_push.py:WahooWeightPushService.push`, `retry_pending` | `sent`, `unchanged`, `pending`, `off`; no message |

## Food and nutrition databases

Open Food Facts and Yazio use their own bounded transport (`request_json`, timeout 10 s, body cap 500,000 bytes, redirects refused), a 24 h response cache of 256 entries and a per-process request limit. BLS is a bundled local file with no network call.

| # | Method and path | Kind | Purpose | Caller | Retry and limits | Error mapping |
| --- | --- | --- | --- | --- | --- | --- |
| O1 | `GET https://world.openfoodfacts.org/cgi/search.pl?search_terms&search_simple=1&action=process&json=1&page_size=5&fields&tagtype_0=countries&tag_contains_0=contains&tag_0=germany&lc=de` | read | Text search (OFF's documented search endpoint) | `providers/open_food_facts.py:OpenFoodFactsClient.search` <- `nutrition/food_database.py:FoodDatabaseService._off_search` | none; 9 per minute; after a 429 blocked for `max(60 s, Retry-After)` | 429 `Open Food Facts begrenzt die Anfragen. Bitte später erneut versuchen.`; local limit `Lebensmittelsuche ist kurzzeitig begrenzt. Bitte später erneut versuchen.` (429 `food_database_rate_limited`); 404 `Produkt nicht gefunden.`; other 502 `food_database_unavailable` `Open Food Facts ist momentan nicht verfügbar. Verpackungswerte verwenden oder Schätzung kennzeichnen.` |
| O2 | `GET https://world.openfoodfacts.org/api/v3/product/{barcode}?fields&lc=de` | read | Barcode lookup | `OpenFoodFactsClient.product` <- `FoodDatabaseService._off_product` | none; 14 per minute, as O1 | as O1; no values: 404 `Produkt oder Nährwerte nicht gefunden.`; bad barcode 400 `Barcode muss 8 bis 14 Ziffern enthalten.` |
| Y1 | `POST https://yzapi.yazio.com/v22/oauth/token` JSON password grant (the app's public client pair) | read (sign-in) | Sign in; also the explicit Yazio connection check | `providers/yazio.py:YazioClient._grant`, `check_connection` <- `http_api/nutrition.py:NutritionPostRoutes._check_yazio` | none; a rejected sign-in (400, 401, 403) pauses sign-in for 900 s | 503 `food_database_auth_failed` `Yazio hat die Anmeldung abgelehnt. Zugangsdaten prüfen.`, paused `Yazio-Anmeldung ist pausiert. Zugangsdaten prüfen.`; 429 `Yazio begrenzt die Anfragen. Bitte später erneut versuchen.`; other 502 `Yazio ist momentan nicht verfügbar. Nächste Datenquelle verwenden.` |
| Y2 | `POST https://yzapi.yazio.com/v22/oauth/token` JSON refresh grant | read (token) | Renew the access token (60 s margin) | `YazioClient._token` | none; a rejected refresh falls back to Y1 | as Y1 |
| Y3 | `GET https://yzapi.yazio.com/v22/products/search?query&sex&countries&locales` (`sex` only when the profile sex is male or female) | read | Text search, first 8 hits | `YazioClient.search` <- `FoodDatabaseService._yazio_search` | one token renewal after a 401; 20 requests per minute, 429 blocks for `max(60 s, Retry-After)` | as Y1; local limit `Yazio-Suche ist kurzzeitig begrenzt. Bitte später erneut versuchen.`; 403 `version_blocked`: 502 `Yazio lehnt die App-Version ab. YAZIO_USER_AGENT prüfen.`; 404 `Produkt nicht gefunden.` |
| Y4 | `GET https://yzapi.yazio.com/v22/products/{uuid}` | read | One product; up to three candidates when matching a barcode | `YazioClient.product`, `barcode` <- `FoodDatabaseService._yazio_product`, `_yazio_barcode` | as Y3 | as Y3; bad id 400 `Ungültige Yazio-Produkt-ID.`; no values 404 `Produkt oder Nährwerte nicht gefunden.`; not configured 409 `Yazio ist nicht eingerichtet.` |

## Web Push

Notifications to the athlete's phone (#3914). Only Chrome (FCM) and Firefox (Mozilla autopush) endpoints are stored and called (`push/web_push.py:PUSH_HOSTS`); the endpoint comes from the browser's subscription. The payload is encrypted for the browser (RFC 8291, aes128gcm) and signed with the app's VAPID key (RFC 8292); the push service sees no text. Endpoints and keys are never logged.

| # | Method and path | Kind | Purpose | Caller | Timeout | Retry | Error mapping |
| --- | --- | --- | --- | --- | --- | --- | --- |
| P1 | `POST <subscription endpoint>` on `fcm.googleapis.com` or `updates.push.services.mozilla.com`, https, no redirects, `TTL: 43200` | write | Deliver one notification to one device | `push/web_push.py:send` <- `push/service.py:PushService.notify` <- `push/checks.py:PushChecks.check` (daily loop) | 10 s | none; the event is recorded as sent before delivery | 404/410 removes the subscription; any other non-2xx or no answer counts as failed for that type; nothing is shown to the athlete |