# view-refresh-and-client-state Specification

## Purpose

Describe device snapshots, session-scoped client state, view loading, explicit refresh, and sync-event/poll recovery. A cached view is a device read snapshot, not evidence of current provider data or queued offline writes. Nutrition reads and provider refresh semantics are specified by `nutrition-diary-and-targets` and `nutrition-provider-sync`; shell/controls by `web-pwa-and-accessibility`. Source and existing tests were inspected; the handoff distinguishes actual bounded test execution from unexecuted browser scenarios.

## Requirements

### Requirement: API calls preserve session and response semantics
The client SHALL send same-origin credentials and the current CSRF token for mutations, retain safe status/reason/retry metadata on errors, and reject malformed responses. It SHALL only retry a CSRF-failed mutation when a session-status read supplies a changed token.

#### Scenario: Mutation with refreshed CSRF
- **WHEN** a state-changing request receives 403 and a no-store auth-status request changes the CSRF cookie
- **THEN** the client retries once with the new token; an unchanged token does not cause repeated mutation attempts.

#### Scenario: Network, HTTP, or malformed success
- **WHEN** the request has no response, returns an error, or reports success with invalid JSON/shape or a missing required confirmation
- **THEN** the client surfaces a bounded error with available status/reason/retry delay instead of treating the write as confirmed.

#### Scenario: Timeout or old-session response
- **WHEN** a request exceeds its configured deadline or resolves after session generation changed
- **THEN** the timeout/cancellation or superseded-session result cannot silently update the current session's UI.

Evidence: `public/api.js::send`, `public/api.js::request`, `public/api.js::readResponse`, `public/shared.js::api`; `e2e/contracts.spec.js::JSON errors retain status, reason and retry delay`, `e2e/contracts.spec.js::a delayed old-session 401 cannot log out the new session`, `e2e/contracts.spec.js::profile invalid JSON and incomplete success preserve the dirty draft`. Token-retry policy is inspected source evidence; these named tests are not a complete CSRF transport matrix.

### Requirement: Device reads are cached with bounded precedence
The client SHALL retain a last loaded state snapshot and up to twenty-four recent view responses; the view cache SHALL be tied to the current asset set.

#### Scenario: View read and asset update
- **WHEN** a recent view is reopened or a saved view cache belongs to other assets
- **THEN** matching current-asset reads can display while loading; obsolete view-cache entries are not treated as current-asset responses.

#### Scenario: Storage unavailable or full
- **WHEN** browser storage rejects writes
- **THEN** cache failures do not block the application, lower-priority view cache gives way to state storage, and invalid cache JSON is ignored.

### Requirement: Startup distinguishes cached state from fresh bootstrap
The client SHALL show compatible stored reads promptly while authentication and fresh state load, and show a noninteractive update-loading screen for a snapshot from different assets. Stored data SHALL not establish fresh server versions or trigger notifications as newly loaded state.

#### Scenario: Normal cached start
- **WHEN** a compatible snapshot exists
- **THEN** it can appear immediately while auth/bootstrap refreshes it.

#### Scenario: Start after asset update
- **WHEN** a saved snapshot belongs to an earlier asset set
- **THEN** update processing stays visible until fresh bootstrap/state is available; when the server cannot be reached, or the fresh start data fails to load, the start falls back to the stored data and retries authentication later.

#### Scenario: Slow or failed area
- **WHEN** one startup area is slow or fails while others load
- **THEN** usable prior values remain for the pending/failed area while successful areas replace and save their own data; placeholders are not persisted as a successful full read.

#### Scenario: Start data contract
- **WHEN** the client reads `GET /api/bootstrap`
- **THEN** the fields, the area fields that stay empty as shape witnesses of the stored snapshot, and the inputs of each `state_versions` marker are those of `docs/bootstrap-contract.md`, whose field table is generated from the running build and checked by a test

Evidence: `public/auth.js::bootstrapAuth`, `public/auth.js::showStateSnapshot`, `public/state-loader.js::withShownSnapshotAreas`, `public/state-loader.js::render`; `e2e/update-start.spec.js::a start after an update shows the update loading screen until fresh data loads @responsive`, `e2e/update-start.spec.js::a start after an update whose fresh data fails shows the stored data @responsive`, `tests/state-loader-startup.test.cjs::snapshot data never overrides the startup bootstrap or claims its versions`, `tests/state-loader-startup.test.cjs::a failed area keeps its previous snapshot value while the others are stored early`, `tests/test_server_database.py::ServerDatabaseTests.test_bootstrap_contract_is_current`.

### Requirement: Session and privacy transitions invalidate device state
The client SHALL clear cached state, view reads, and recent messages when login becomes required or privacy data is deleted, and invalidate already-started loads so deleted or previous-session data cannot reappear.

#### Scenario: Logout or current-session unauthorized response
- **WHEN** successful logout, an unauthenticated start, or a current-session 401 requires login
- **THEN** cached athlete reads are removed, streams/queues and view state are reset, and the app is locked.

#### Scenario: Privacy deletion during a read
- **WHEN** a load started before confirmed privacy deletion resolves afterward
- **THEN** its old sequence/cache epoch cannot render or save deleted records.

#### Scenario: Replaced login session
- **WHEN** the athlete logs in again before an old session's delayed load or receipt returns
- **THEN** generation checks keep that old result from affecting the new session.

Evidence: `public/auth.js::showLogin`, `public/state-loader.js::clearStateSnapshot`, `public/settings.js::deletePrivacyData`; `tests/state-loader-startup.test.cjs::a load that started before a privacy deletion is dropped`, `tests/state-loader-startup.test.cjs::area responses of a replaced session or load are neither rendered nor stored`, `e2e/contracts.spec.js::a delayed receipt cannot alter a new session`.

### Requirement: Independent area loads render as they arrive
The client SHALL start independent requested area reads alongside bootstrap, render successful current results without waiting for slower areas, and coalesce overlapping requests into bounded follow-up loads while retaining accurate requested versions.

#### Scenario: Fast area and slow area
- **WHEN** one requested area arrives before another
- **THEN** the fast area's current data renders and becomes cacheable without waiting for the slower response.

#### Scenario: Overlapping refreshes
- **WHEN** more reload requests arrive while a load is running
- **THEN** requested areas merge into a follow-up load and a version already requested is not redundantly requested again.

#### Scenario: Newer load supersedes older work
- **WHEN** a load sequence or session is replaced
- **THEN** late old-area results neither render nor write caches and cannot claim versions that arrived after their request started.

Evidence: `public/state-loader.js::loadState`, `public/state-loader.js::renderAreasAsTheyArrive`, `public/state-loader.js::load`, `public/sync-status.js::changedSyncAreas`, `backend/http_api/state_versions.py::StateVersionService.versions`, `backend/db/repositories.py::StateVersionRepository.counters`; `tests/test_state_versions.py::StateVersionServiceTests.test_versions_preserve_exact_public_markers_and_read_scope`, `tests/reload-coalescing.test.cjs::a changed server version reloads the areas that show it`, `tests/state-loader-startup.test.cjs::area reads start before the bootstrap response arrives`, `tests/state-loader-startup.test.cjs::each area is rendered and stored as soon as it arrives, without waiting for a slower one`, `tests/reload-coalescing.test.cjs::reloads requested during a load run as one follow-up`, `tests/reload-coalescing.test.cjs::a live load records the version it was started for, not one that arrived while it ran`.

### Requirement: Explicit view refresh reports only its matching view
The client SHALL issue one refresh at a time per refresh control, retain visible values during refresh, and report completion only after the matching view reload succeeds. Route, selected date/period, and view key SHALL guard delayed results.

#### Scenario: Successful, partial, or local refresh
- **WHEN** a synchronous refresh or completed job reports success, partial, or local status
- **THEN** the matching view reloads and announces the corresponding full, partial, or local result after reload succeeds.

#### Scenario: Repeated click or changed selection
- **WHEN** the control is clicked again while running or the athlete changes route, date, query, or period before completion
- **THEN** duplicate refresh is suppressed and the superseded result does not announce success or repaint the wrong selected view.

#### Scenario: Failure or already-running operation
- **WHEN** refresh/reload fails or the server reports an existing running refresh
- **THEN** failure is shown without a success announcement, or already-running status is shown without unnecessary reload; controls recover from busy state.

Evidence: `public/view-refresh.js::AppViewRefresh.create`, `public/nutrition.js::nutritionRefresh`; `tests/view-refresh.test.cjs::does not announce or reload when the route or selected request changed`, `tests/view-refresh.test.cjs::reports a refresh reload failure instead of announcing success`, `tests/view-refresh.test.cjs::waits for a queued job and reports partial completion after reloading`, `e2e/view-refresh.spec.js::@responsive view refresh targets its active area and ignores stale views`.

### Requirement: Refresh scope follows active domain and selection
The client SHALL use the active nutrition refresh endpoint and selected area/period rather than invoking broad sync or nutrition export. Nutrition product refresh SHALL preserve the selected query; body refresh SHALL let the server choose the athlete-local date.

#### Scenario: Nutrition refresh
- **WHEN** the athlete refreshes diary, history, body, or products
- **THEN** the client sends only the matching nutrition area and relevant date/period; it never substitutes `/api/nutrition/sync` for refresh.

#### Scenario: Product query and lookup race
- **WHEN** a selected product search is refreshed or a barcode result arrives while a background product list is loading
- **THEN** the selected query is retained and the older background result cannot overwrite the newer explicit lookup.

### Requirement: Lazy reports and details retain cache and request ownership
The client SHALL load expensive read views when needed, cache appropriate read responses by path and state version, and reject obsolete route results.

#### Scenario: Revisit a cached read
- **WHEN** an unchanged path/state-version is requested again
- **THEN** its cached or in-flight read can be reused; explicit invalidation permits a new read.

#### Scenario: Slow or failed read
- **WHEN** a read fails or exceeds its fifteen-second deadline
- **THEN** the failure is shown as a retryable error instead of a permanent loading line, and the failed request is not kept in the cache, so the retry reads again.

### Requirement: Background updates coordinate events and polling
The client SHALL use authenticated state events when available, coalesce changed-area reloads, reconnect with bounded backoff, and fall back to status polling when event delivery is unavailable or stale. Hidden/offline views SHALL release their active polling/event resources appropriately.

#### Scenario: Healthy event stream
- **WHEN** ready/heartbeat and state-change events arrive
- **THEN** replay baseline is respected and changed areas coalesce.

#### Scenario: Event interruption
- **WHEN** event delivery fails
- **THEN** reconnect/poll fallback remains bounded; each visible tab polls the local status endpoint itself.

#### Scenario: Active sync and visibility change
- **WHEN** sync is running, idle, hidden, or offline
- **THEN** the ordinary sync poll uses active/idle/retry intervals and hidden/offline transitions close events or release/abort the relevant poll; returning visible triggers fresh status checking.

Evidence: `public/sync-status.js::connectStateEvents`, `public/sync-status.js::handleStateEvent`, `public/sync-status.js::pollSyncStatus`; `tests/reload-coalescing.test.cjs::the status is not polled every 1.5 seconds while the event stream is healthy`, `tests/reload-coalescing.test.cjs::a silently stalled event stream switches to the fast check once it counts as stale`, `e2e/state-events.spec.js::hidden and offline pages release status streams and resume only one connection`.

### Requirement: Request deadlines and error reasons

The client SHALL abort a request after 25 seconds unless its call sets another deadline: 10 seconds for the start session check, 15 for a read, 55 for a Garmin login, 60 for a connection check, 90 for the start data and 130 for the backup, privacy export, log and diagnostics downloads. An ordinary request's abort SHALL read "Der Server antwortet nicht innerhalb von N Sekunden.".

#### Scenario: Abort text of a download
- **WHEN** a 130-second download exceeds its deadline
- **THEN** it reads "Der Download konnte nicht innerhalb von zwei Minuten bestätigt werden."

#### Scenario: No response
- **WHEN** the request fails without a response
- **THEN** the error has status 0, reason `network_error` and the text "Keine Verbindung zum Server. Prüfe dein Netzwerk und versuche es erneut."

#### Scenario: Malformed success
- **WHEN** a success is not JSON, not an object, or an empty object for a mutation
- **THEN** the reasons are `invalid_json`, `invalid_shape` and `empty_confirmation` and the write is not treated as confirmed

#### Scenario: Retry hint and upstream reasons
- **WHEN** the response has `Retry-After` (seconds or a date) or `retry_after_seconds`, or a reason starting with `upstream_`
- **THEN** the header wins and " Bitte in N Sekunden erneut versuchen." is appended, and a fixed German text replaces the server text of an upstream reason

Evidence: `public/api.js` (`REQUEST_TIMEOUT_MS`, `REMOTE_ACTION_TIMEOUT_MS`, `request`, `responseError`, `safeErrorMessage`); `public/state-loader.js::loadState`; `public/auth.js::bootstrapAuth`; `public/components.js` (`DATA_LOAD_TIMEOUT_MS`); `public/shared.js::downloadRequest`. Tests: `e2e/contracts.spec.js::JSON errors retain status, reason and retry delay`; `e2e/coach.spec.js::provider-backed API calls outlast their server deadlines`; `tests/test_server_frontend.py::test_frontend_api_errors_and_live_status_contracts`.

### Requirement: Device storage keys and privacy

Device data SHALL live in `localStorage` under `coach-state-snapshot` and `coach-view-cache` and SHALL never contain credentials, session tokens or the CSRF token. The snapshot SHALL carry its asset set, a contract number (currently 3) and its save time; a snapshot of another contract is neither shown nor reused.

#### Scenario: Save timing
- **WHEN** loaded data is rendered
- **THEN** the snapshot is saved one second later, once per burst, and at once when the page is hidden or left; placeholder data is never saved

#### Scenario: Keys that survive logout
- **WHEN** the device data is cleared
- **THEN** only the two keys above are removed; the appearance choice and the last activity time stay

Evidence: `public/state-loader.js` (`STATE_SNAPSHOT_KEY`, `CHAT_CACHE_KEY`, `VIEW_CACHE_KEY`, `STATE_SNAPSHOT_CONTRACT`); `public/state-loader.js::saveStateSnapshot`; `public/state-loader.js::clearStateSnapshot`; `public/app.js` (visibility and `pagehide` listeners). Tests: `tests/state-loader-startup.test.cjs::a snapshot of an older key shape is neither shown nor reused for a failed area`; `tests/state-loader-startup.test.cjs::a completed load schedules one coalesced snapshot save`; `tests/state-loader-startup.test.cjs::placeholder data is never saved and only a bootstrap load replaces it`; `tests/state-loader-startup.test.cjs::the typed password, the session and the CSRF token never reach device storage`; `tests/state-loader-startup.test.cjs::an unauthenticated start clears the stored data that it showed, an unreachable server keeps it`.

### Requirement: State areas and their reads

The client SHALL load state in the areas body (`/api/body/history`) and profile (`/api/profile`), beside the bootstrap.

#### Scenario: Start
- **WHEN** the session is confirmed
- **THEN** both areas are loaded locally and each renders as it arrives; a failed area keeps its stored snapshot values

#### Scenario: Changed version markers
- **WHEN** a sync status reports new `state_versions` markers
- **THEN** the markers of the body and profile data reload the matching area

### Requirement: Background update timing

The event stream client SHALL reconnect after 1 second, doubling to at most 30 seconds, and reset the delay only after a stream stayed open for 30 seconds. A stream without any event for 45 seconds SHALL count as stale. The sync status SHALL be polled every 1.5 seconds while a sync runs, every 60 seconds when idle and after 5 seconds on failure.

#### Scenario: Events before the first ready
- **WHEN** the first stream after a state load replays earlier events
- **THEN** they do not trigger reloads

#### Scenario: Event to area mapping
- **WHEN** an event arrives after the baseline
- **THEN** `provider` and `sync` events (status `completed` or `error`) reload the body area and `reset` all areas; reloads are merged for 400 ms
