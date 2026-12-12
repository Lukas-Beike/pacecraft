# web-pwa-and-accessibility Specification

## Purpose

Describe the private athlete-facing PWA shell, navigation, accessible controls, safe content, and operational UIs. This is an inspected brownfield contract, not a claim of full browser execution or universal accessibility compliance. Durable profile, history/undo, authentication, credentials, backup/restore, and privacy effects belong to their domain specifications. Nutrition behavior is specified in `nutrition-diary-and-targets` and `food-catalog-and-meal-library`; refresh/cache behavior in `view-refresh-and-client-state`; notification behavior in `notifications`.

## Requirements

### Requirement: Hash navigation selects one semantic active view
The client SHALL provide nutrition and more navigation (Ernährung, Mehr) with supported subroutes, an active-page indication, browser history, and focus transfer. Unknown hashes SHALL resolve to the diary (`#nutrition/diary`).

#### Scenario: Direct or back navigation
- **WHEN** the athlete selects or returns to a recognized hash
- **THEN** the matching panel and segment render once, inactive panels stay hidden, and navigation exposes the current page.

#### Scenario: Keyboard shortcuts for the main views
- **WHEN** the athlete presses Alt+1 or Alt+2 while no text field has focus and no dialog or popover menu is open
- **THEN** Alt+1 opens Ernährung and Alt+2 opens the Mehr menu sheet; with Ctrl or AltGr, while typing or behind a dialog or menu nothing changes; the Mehr button and the back link of Mehr name their key in `aria-keyshortcuts` (Alt+2, Alt+1), and Mehr › App lists the keys in a collapsed "Tastenkürzel" section on screens at least 768 px wide.

#### Scenario: Mehr menu
- **WHEN** the athlete activates the Mehr button in the Ernährung header
- **THEN** a modal bottom sheet titled "Mehr" lists Profil, Anbindungen, App and Betrieb & Diagnose as full-width links to their `#more/...` routes; focus stays inside it, Esc or a tap on the scrim closes it and focus returns to the button, and the Mehr page offers a back link "← Ernährung".

#### Scenario: Unsaved profile form
- **WHEN** navigation would leave a dirty profile panel
- **THEN** the athlete can cancel discarding edits and remain on that route; ordinary navigation does not silently drop the dirty form.

Evidence: `public/navigation.js::AppRouter.navigate`, `public/shared.js::restoreRouteScroll`, `public/views.js::renderPlanSegments`; `e2e/navigation.spec.js::@responsive each hash navigation renders its target once`, `e2e/navigation.spec.js::@responsive Alt+1 opens Ernährung and Alt+2 the Mehr menu outside text fields, both are listed in App`, `e2e/navigation.spec.js::@responsive the Mehr menu is a modal sheet that traps the focus and closes on Esc and a tap on the scrim`, `e2e/coach.spec.js::login, main views, dialog and profile form state`, `e2e/settings-hub.spec.js::@responsive sports are toggle chips of at least 44 px and need no hint`, `e2e/contracts.spec.js::plan overview deep link focuses and reveals today after loading`; `tests/navigation-state.test.cjs::old links to the Coach still land somewhere useful (#4404)`.

### Requirement: Responsive controls remain named and keyboard reachable
The client SHALL use semantic labels, focusable controls and scroll regions, current-route indications, and responsive layouts for the supported mobile, tablet, and desktop views. Icon actions SHALL retain accessible names and the existing touch target sizing.

#### Scenario: Narrow viewport or on-screen keyboard
- **WHEN** the viewport narrows, rotates or an on-screen keyboard shrinks the visible area
- **THEN** the controls remain reachable using the visible viewport and safe-area layout instead of being covered by navigation; the page has no field that docks above the keyboard.

#### Scenario: Large text size
- **WHEN** the text size grows up to 200 %
- **THEN** the Mehr menu and the status strip wrap their text, so neither clips text nor leaves the viewport, and the rows of Verlauf's fit scale ("Welche Quelle trifft dein Gewicht?") in a card narrower than 16rem put the lane on its own full-width line under the name and value, so it keeps a usable width (#4869).

#### Scenario: Dialog opens and closes
- **WHEN** an accessible application dialog opens and later closes
- **THEN** initial focus enters an available control and returns to the connected, enabled originating control when appropriate.

#### Scenario: Tables, charts, and reduced motion
- **WHEN** content exceeds the viewport or reduced motion is requested
- **THEN** designated scroll regions remain keyboard focusable and labelled, chart/table alternatives remain available, and reduced-motion CSS applies to the relevant animations.

#### Scenario: One press on a dialog's save (#4450)
- **WHEN** the athlete presses a dialog's primary action once, also while a read of the dialog is still running or a field holds the focus
- **THEN** the write goes out; a save the browser refuses focuses the first invalid field (opening its collapsed row) and keeps the field's message in the dialog's status line until the next input.

Evidence: `public/components.js::showAccessibleDialog`, `public/components.js::restoreDialogFocus`, `public/components.js` (the `invalid`, `input` and `mousedown` listeners), `e2e/dialog-one-press.spec.js`, `public/shared.js::updateMobileViewportLayout`, `public/shared.js::makeScrollRegionFocusable`, `public/styles.css` (touch targets, safe-area, focus-visible, reduced-motion, large-text navigation container rules); `e2e/coach.spec.js::core views satisfy WCAG AA checks`, `e2e/text-reflow.spec.js::@responsive navigation and banners keep their text inside at 200 % text size`. These tests were inspected; no browser accessibility scan ran here.

### Requirement: Installable shell has a coherent offline asset set
The PWA SHALL advertise a standalone manifest named "Fuelcraft" (short name "Fuelcraft") and precache the current shell asset set. The server SHALL stamp the `?v=` asset versions and the service worker cache name `pacecraft-<hash>` from the content of the shell assets when serving; source files carry no versions. API requests and non-GET mutations SHALL NOT be cached.

#### Scenario: Fresh installation
- **WHEN** the service worker installs successfully
- **THEN** the declared current shell, scripts, styles, icons, and manifest are cached as one versioned set.

#### Scenario: Asset update
- **WHEN** a new worker installs and activates
- **THEN** it takes over at once, obsolete shell caches are removed and clients are claimed; versioned asset requests use their matching cached URL or fetch/cache that exact asset.

#### Scenario: Release asset set
- **WHEN** the shell assets change
- **THEN** every stamped reference in the served `index.html` appears in the served service-worker precache list, and the cache name changes exactly when a cached asset changes.

#### Scenario: Open page after an update
- **WHEN** a replaced worker takes control of an open page
- **THEN** the page reloads once, only while no unsaved edit, pending input, load or open dialog would be lost; otherwise the reload waits until the page is hidden or the blocker ends.

#### Scenario: Offline or slow navigation
- **WHEN** navigation cannot reach the server or exceeds the shell's short network wait and a cached page exists
- **THEN** the cached shell can start; API writes are not queued for later delivery, except the own-entry saves of the offline outbox (`offline-outbox` requirement below), and loaded data freshness remains governed by `view-refresh-and-client-state`.

Evidence: `public/service-worker.js` (install/activate/fetch listeners, `CACHE`, `ASSETS`, `VERSIONED_ASSETS`), `public/manifest.webmanifest`, `public/notifications.js::registerServiceWorker`, `public/notifications.js::reloadForUpdateWhenSafe`; `e2e/contracts.spec.js::fresh service worker keeps the current shell available offline`, `tests/test_server_frontend.py::ServerFrontendTests.test_pwa_asset_versions_match_service_worker_precache`, `e2e/update-reload.spec.js::a service worker update keeps a typed draft and reloads once it is cleared`, `tests/test_server_frontend.py::ServerFrontendTests.test_service_worker_caches_only_versioned_static_assets_and_not_api`, `tests/test_server_frontend.py::ServerFrontendTests.test_nutrition_and_view_refresh_assets_are_served_as_immutable_javascript`, `e2e/offline-errors.spec.js::the offline banner says that entries wait and are sent later @responsive`. The manifest name and short name have no covering test.

### Requirement: Locked and failing sessions show concrete safe states
The client SHALL keep the application behind the required login dialog until successful authentication, distinguish login failure reasons, clear device state when authentication ends, and show bounded connectivity and maintenance states.

#### Scenario: Dismiss locked login
- **WHEN** Escape or dialog closure is attempted while login is required
- **THEN** the login remains required and focus returns to the password field rather than leaving an inaccessible blank app.

#### Scenario: Rejected or rate-limited login
- **WHEN** a wrong password, rate limit, transient server failure, persistent configuration error, timeout, or missing connection occurs
- **THEN** the UI displays the corresponding message, using the returned retry delay where supplied, and restores the login control for retry.

#### Scenario: Start session check
- **WHEN** the client starts
- **THEN** it reads `/api/auth/status` with a 10-second deadline; an authenticated answer loads the state, an unauthenticated one clears the device data and shows the login, and no answer keeps shown device data and retries after 15 seconds or when the browser reports `online`, or shows the login with "Server nicht erreichbar." when none is shown

#### Scenario: Login message texts
- **WHEN** a login fails with HTTP 429
- **THEN** it reads "Zu viele Anmeldeversuche. Bitte in etwa N Minuten erneut versuchen." (N seconds below one minute, no time without a hint); a 5xx with a retry hint, a 502, a 504 or a non-JSON answer reads "Der Server startet gerade oder ist ausgelastet. Bitte in wenigen Sekunden erneut versuchen.", and every other failure shows the server or transport message

#### Scenario: Loading texts and logout
- **WHEN** the shell is not yet shown, or the athlete chooses "Abmelden"
- **THEN** it reads "Ernährung wird geladen…" or, after an asset update, "Update wird verarbeitet…"; unsaved changes are confirmed first, then "Abmelden?" is confirmed, and a failure other than 401 shows "Abmelden fehlgeschlagen. Bitte erneut versuchen." and keeps the app open

#### Scenario: Logout or maintenance
- **WHEN** confirmed logout succeeds, a current-session 401 arrives, or restore maintenance is active
- **THEN** the client clears/locks according to the session contract or shows the maintenance pause; a failed logout leaves the session available for retry.

Evidence: `public/auth.js::installLoginDialogGuards`, `public/auth.js::loginErrorMessage`, `public/auth.js::logout`, `public/auth.js::showLogin`, `public/sync-status.js::renderMaintenanceStatus`; `e2e/login-dialog.spec.js::Escape keeps the login dialog open and logout shows it again @responsive`, `public/auth.js::bootstrapAuth`, `public/auth.js::retryBootstrapAuth`, `public/auth.js::showAppShellLoading`, `tests/frontend-failure-paths.test.cjs::a failed logout request keeps the app open, reports the error and allows a retry`, `e2e/update-start.spec.js::a start after an update without a reachable server shows the stored data @responsive`, `tests/login-errors.test.cjs::a rate-limited login names the wait from Retry-After`, `tests/login-errors.test.cjs::a lasting server error keeps its own message instead of asking to retry`.

### Requirement: Offline outbox keeps the athlete's own entries until they are sent
The client SHALL keep a new meal (from the product dialog, a saved meal or a composed meal), a weight, a body fat percentage and a skinfold measurement in the device database (IndexedDB) when the request could not reach the server, show them as not yet sent, and send each exactly once when the app is reachable again. Without IndexedDB a save SHALL fail with the offline error as before.

#### Scenario: Save without a connection
- **WHEN** the athlete saves a weight while the server cannot be reached
- **THEN** the dialog closes with "wartet, noch nicht gesendet" and the strip shows "1 Eintrag wartet" with a list offering "Erneut senden" and "Verwerfen".

#### Scenario: Only unreachable saves are queued
- **WHEN** the server answers a save with any status, or the request is a sync, refresh, deletion, product change or undo
- **THEN** nothing is queued and the normal message shows.

#### Scenario: Replay
- **WHEN** the app starts, the browser comes back online or the status polling reaches the server
- **THEN** the waiting entries are sent one at a time in creation order with the session and CSRF token, each with its first `Idempotency-Key`; a network failure stops the pass, and the server answers a repeated key on the same path from its stored result without writing and refuses it on another path with 409.

#### Scenario: Refused entry
- **WHEN** a waiting entry is answered with a 4xx other than 401, 403, 408 and 429
- **THEN** it stays as "abgelehnt" with the server's message, later entries go on, and the athlete can resend or discard it.

#### Scenario: Edit a refused entry
- **WHEN** the athlete chooses "Bearbeiten" on an "abgelehnt" entry and saves in the dialog that opens, filled with the queued values
- **THEN** the entry is replaced at the same place in the creation order, as waiting with its error cleared and a new `Idempotency-Key`, and a send pass starts; an entry discarded or cleared meanwhile is not brought back, and "Erneut senden" keeps the key.

#### Scenario: Saved meals, composed meals and skinfolds (#4915)
- **WHEN** the athlete logs a saved meal or a composed meal, or saves a skinfold measurement, while the server cannot be reached
- **THEN** each waits like any entry and is sent once with its `Idempotency-Key` (`POST /api/nutrition/templates/log`, `POST /api/nutrition/entry`, `PUT /api/body/skinfolds`); a skinfold replay whose key the server already answered pushes nothing to Garmin again, and only a weight, a body fat and a product meal offer "Bearbeiten" on a refused entry.

#### Scenario: Home-screen shortcuts (#4915)
- **WHEN** the athlete starts the app from the "Mahlzeit eintragen", "Gewicht eintragen" or "Barcode scannen" shortcut of the installed app (`manifest.webmanifest` `shortcuts`)
- **THEN** the app opens that screen and, after its first render, the matching sheet (`?capture=meal|weight|barcode`, taken from the URL once); an unknown value opens the start screen only.

#### Scenario: Logout and purge
- **WHEN** the athlete logs out or confirms the local data purge
- **THEN** the outbox is cleared; a 401 keeps it.

Evidence: `public/outbox.js`, `public/status-strip.js::statusStripAction`, `public/sync-status.js::pollSyncStatus`, `public/auth.js::logout`, `public/settings.js::deletePrivacyData`, `backend/http_api/idempotency.py::IdempotencyStore`, `backend/http_api/handler.py::RequestHandler._handle`; `public/auth.js::runCaptureShortcut`; `tests/outbox.test.cjs`, `tests/test_idempotency.py::IdempotencyHttpTests`, `e2e/offline-outbox.spec.js`, `e2e/capture-shortcuts.spec.js`.

### Requirement: One status strip ranks the notices above every screen
The client SHALL show at most one status strip above every screen: the most severe notice as text, the others behind a count button. Severity SHALL rank the start loading notice, which shows alone, then maintenance, offline, outbox entries, sync error, data load failure, provider attention, Garmin hint and the Intervals.icu key hint, which appears only when nothing else does and can be dismissed.

#### Scenario: Sync error
- **WHEN** the last sync of the app failed and the athlete is not on Mehr
- **THEN** the notice "Synchronisierung benötigt Aufmerksamkeit" shows the error; no notice names the Coach or a model key.

#### Scenario: Age of device data
- **WHEN** the offline or load-failure notice shows data from the device
- **THEN** it states the age of that data: "Stand gerade eben" below one minute, "Stand vor N min" below one hour, "Stand vor N h" below 48 hours, else "Stand vor N Tagen"; the label is refreshed every 60 seconds.

#### Scenario: Announcement and dismissal
- **WHEN** the strip changes or the athlete dismisses the Intervals.icu key hint
- **THEN** only a critical notice is announced as `alert`, others as `status`, and an unchanged strip is not rendered again; the dismissed hint stays hidden for the browser session and focus moves to the main region.

#### Scenario: Several notices at once
- **WHEN** the browser is offline, a sync reports an error and a provider needs attention
- **THEN** one strip shows the offline notice with a "+N Hinweise" button ("+1 Hinweis" for one further notice), and the button lists the sync error.

#### Scenario: Low screen
- **WHEN** the viewport is lower than 500 px
- **THEN** the strip is one line and non-critical notices appear only as a count button.

Evidence: `public/status-strip.js::statusStripItems`, `public/status-strip.js::renderStatusStrip`, `public/shared.js::renderStatus`, `public/sync-status.js::renderProviderAttention`, `public/settings.js::thresholdStatusItem`; `e2e/status-strip.spec.js::@responsive due equipment is one notice of the strip that opens Mehr › Ausrüstung`, `tests/analysis-presentation.test.cjs::the equipment notice names exceeded targets first and never archived items or items without a target`, `e2e/status-strip.spec.js::@responsive offline, a sync error and the missing Intervals.icu key show one strip`, `tests/status-strip.test.cjs::the strip ranks notices by the athlete's order and shows only one as text`, `tests/status-strip.test.cjs::the loading notice stands alone`.

### Requirement: Mehr groups settings under one title with text status and a structured profile
The client SHALL show the settings areas under the fixed title "Mehr" as one swipeable row whose active area is filled, open on Profil, and show every provider connection as one collapsible card that states its status as a text chip (Verbunden, Nicht eingerichtet, Fehler or Nicht geprüft). The profile SHALL be collapsible sections with a one-line summary each and a save bar that stays in view at the bottom and shows the unsaved state.

#### Scenario: Status without colour
- **WHEN** the athlete opens Anbindungen
- **THEN** the cards (Garmin, Wahoo, Intervals.icu, MCP, Yazio) are collapsed and each shows only its name and a text chip with a coloured dot, and the Garmin card names the Personal API key and the SDK login in words once one is set up (an unset card shows its chip alone).

#### Scenario: One card per connection
- **WHEN** the athlete opens a card or follows a setup link for one provider
- **THEN** that card opens with its status, freshness and retry history, credentials, settings and actions and no other provider's fields; several cards can be open at once.

#### Scenario: A check fills a not yet checked chip
- **WHEN** a configured Intervals.icu card shows "Nicht geprüft" and the athlete runs "Verbindung prüfen"
- **THEN** its chip shows "Verbunden" after a successful check and "Fehler" after a failed one, also after a reload while the server keeps the result.

#### Scenario: A reload keeps a connected chip
- **WHEN** the page is reloaded and the server reports that the last check or the last use of a configured Intervals.icu or Yazio card succeeded or failed
- **THEN** the chip shows "Verbunden" after a success and "Fehler" after a failure, and "Nicht geprüft" only while the server knows neither; loading the card sends no provider request.

#### Scenario: Unsaved profile
- **WHEN** a profile field changes
- **THEN** the save bar appears with "Ungespeichert" until the profile is saved and then goes away; a closed section opens when it holds an invalid value.

Evidence: `public/connection-status.js::openConnectionCard`, `public/connection-status.js::garminSourceLines`, `public/sync-status.js::renderProviderFreshness`, `public/views.js::profileSummaries`; `e2e/settings-hub.spec.js::sports are toggle chips of at least 44 px and need no hint @responsive`, `e2e/settings-hub.spec.js::@responsive the seven connections start collapsed and name their status in words`, `e2e/settings-hub.spec.js::@responsive an open card holds only its own provider's status, access, settings and actions`, `e2e/provider-actions.spec.js::@responsive the setup line is shown on every tab and Jetzt einrichten opens the Intervals.icu card`, `tests/provider-checks.test.cjs::Intervals.icu and Claude chips follow the last explicit check, also after a reload`, `tests/settings-hub.test.cjs::the Intervals.icu detail names the last export, also one that was no library push`, `e2e/provider-checks.spec.js::@responsive Intervals.icu shows the server's last export after a reload and checks nothing`, `e2e/yazio-connection.spec.js::@responsive Yazio shows the server's last check or lookup after a reload without checking`.

### Requirement: Connection UI protects secrets and exposes explicit provider actions
The client SHALL show safe configured/connected/source/freshness states, accept credential input only for explicit saves, and never prefill secret credential values. Provider connection, disconnection, resync, and automatic metric-export consent SHALL remain explicit actions.

#### Scenario: Save credentials or poll connection state
- **WHEN** the athlete saves a credential form or background state renders
- **THEN** only nonblank submitted fields are sent, secret inputs are cleared after success/failure, polling does not overwrite typed input, and stored-value removal requires confirmation.

#### Scenario: Garmin login or MFA
- **WHEN** Garmin requests MFA, completes login, or is disconnected
- **THEN** the card shows the appropriate form/connected state, clears submitted password/code values, and asks before disconnecting.

#### Scenario: Garmin Personal API key hint
- **WHEN** a Garmin Personal API key is configured and the key is rejected, expired, within 14 days of its entered expiry date, or has no expiry date, or the Garmin SDK login was skipped
- **THEN** the Garmin card shows one hint naming the state and the renewal in Garmin Connect Web; a rejected or expired key is marked urgent and raises the provider attention banner, and without a configured key no hint appears. The hint never contains the key.

#### Scenario: Wahoo or export consent
- **WHEN** the athlete starts Wahoo connection or enables the automatic metric export to Intervals.icu
- **THEN** the UI follows only an HTTPS authorization URL or explicit consent action and renders the returned connection/export receipt without browser token exposure.

Evidence: `public/provider-connections.js::saveProviderCredentials`, `public/provider-connections.js::renderGarminCard`, `public/provider-connections.js::toggleMetricExport`, `public/wahoo-connection.js::connectWahoo`, `public/sync-actions.js::fullResync`, `public/sync-status.js::garminKeyHint`; `tests/provider-connections.test.cjs::saving sends only non-blank values and leaves no secret in the DOM`, `tests/provider-connections.test.cjs::re-rendering from polling never writes input values`, `tests/wahoo-connection.test.cjs::only https authorize URLs are followed`, `tests/garmin-key-hint.test.cjs::rejected and expired keys are urgent and name the renewal`, `tests/garmin-key-hint.test.cjs::expiring keys warn with the remaining days`. Provider durable authorization and conflict rules remain in their domain contracts.

### Requirement: Settings preserve explicit choices and unsaved edits
The client SHALL expose profile and operational settings and device appearance choices. Save controls SHALL reflect pending/error state and avoid claiming success without an accepted server response. No screen offers a model, thinking-level or speed choice.

#### Scenario: No model, thinking-level or service-tier choice
- **WHEN** the athlete looks for a model, thinking-level or service-tier choice
- **THEN** none is offered; the model settings, the usage section and the chat reset left with the in-app Coach (#4404).

#### Scenario: Profile save overlaps newer typing
- **WHEN** a profile save is in flight and the athlete continues editing
- **THEN** the newer edits remain visible/dirty; invalid JSON or an incomplete save response does not mark the draft saved.

#### Scenario: Device and read settings
- **WHEN** the appearance changes in Mehr › App
- **THEN** it persists on the device with system/light/dark support.

Evidence: `public/settings.js::saveProfile`, `public/shared.js::applyAppearance`, `public/appearance.js` (early theme projection); `e2e/audit-remediation.spec.js::profile edits made while saving remain dirty and visible`, `e2e/contracts.spec.js::appearance choice updates the theme and survives reload on this device`, `tests/test_server_http.py` (no `calendar_display` in the start data).

### Requirement: Diagnostics and destructive operational controls retain reviewable outcomes
The client SHALL expose operations through their explicit controls, keep downloads and destructive requests visibly pending, request applicable confirmation, and display failures without implying a completed restore/deletion. Diagnostic values SHALL be displayed as inert text.

#### Scenario: Download or delete technical diagnostics
- **WHEN** the athlete requests logs/diagnostics or confirms their deletion
- **THEN** the client uses the corresponding authenticated endpoint, restores controls after completion/error, and shows the returned outcome; formatted log text is not executable HTML.

#### Scenario: Restore or privacy deletion
- **WHEN** the athlete starts restore or typed-confirmed privacy deletion
- **THEN** the UI follows the backup/privacy contract, retains failed-action recovery, and clears session/device state after a successful destructive transition as appropriate.

#### Scenario: Timeout, network failure, or persistent error
- **WHEN** an operational request cannot be confirmed
- **THEN** an error toast remains readable and dismissible, and the UI does not announce success or promise offline deferred delivery, except for an entry kept in the offline outbox, which reads as not yet sent.

Evidence: `public/diagnostics.js::loadLogs`, `public/diagnostics.js::deleteDiagnostics`, `public/settings.js::restoreDatabaseBackup`, `public/settings.js::deletePrivacyData`, `public/settings.js::downloadPrivacyExport`, `public/shared.js::toast`; `e2e/privacy-delete.spec.js::the deletion stays locked while the backup before deletion is running`, `e2e/state-events.spec.js::short-lived status connections back off while logs and diagnostics stay usable`, `e2e/privacy-delete.spec.js::local data deletion requires the exact confirmation text`, `e2e/toast.spec.js::@responsive error toasts are readable, dismissible and stay above the coach composer`, `e2e/offline-errors.spec.js::a failed request without a server response shows an honest German message @responsive`. Backend diagnostic sanitization and restore validation belong to their own domains.

### Requirement: Stamping inputs and refusal

The asset version SHALL be the first 10 hex characters of the SHA-256 of the file content. The service-worker cache name SHALL be computed from the worker source and from every precached path with its content hash, so a file outside the precache list does not change it. Stamping SHALL fail when the worker lacks its `ASSETS` list or the `__ASSET_HASH__` token, or lists a path that is not a static target.

#### Scenario: Unlisted file changes
- **WHEN** a static file that is not precached changes
- **THEN** the cache name stays the same

#### Scenario: Worker lists an unknown file
- **WHEN** `ASSETS` names a path without a static target
- **THEN** stamping raises an error instead of serving a partly stamped shell or worker

Evidence: `backend/http_api/static_assets.py::StaticAssetService._build_stamped`. Tests: `tests/test_server_frontend.py::test_cache_name_follows_cached_assets_and_ignores_the_rest`; `tests/test_server_frontend.py::test_stamping_refuses_a_worker_without_its_cache_token_or_asset_files`; `tests/test_server_frontend.py::test_source_files_carry_no_version_numbers`.

### Requirement: Route table and defaults

The client SHALL recognise exactly the hashes of the router table in `docs/view-catalogue.md` (case-insensitive) and resolve a former route to the one that replaced it. The main links SHALL lead to `#nutrition/diary` and `#more`; `#nutrition` opens Tagebuch and `#more` opens Profil.

#### Scenario: Unknown hash
- **WHEN** the hash is not in the table
- **THEN** the diary opens and the address is replaced by `#nutrition/diary` without a new history entry

#### Scenario: Modified click
- **WHEN** a navigation or segment link is clicked with Ctrl, Cmd, Shift, Alt or a non-primary button
- **THEN** the browser handles the link itself

#### Scenario: Leaving the page with unsaved input
- **WHEN** the page is unloaded while a profile edit exists
- **THEN** the browser's leave confirmation is requested

Evidence: `public/navigation.js::AppRouter.routeFromHash`; `public/navigation.js::AppRouter.syncFromHash`; `public/navigation.js::AppNavigation`; `public/app.js` (link click and `beforeunload` listeners); `public/shared.js::hasUnsavedChanges`. Tests: `e2e/navigation.spec.js::@responsive each hash navigation renders its target once`; `tests/navigation-state.test.cjs::a hash names a known route in any case, and a removed route falls back to the Kalender`; `tests/navigation-state.test.cjs::the route parts fall back to the first plan segment and the connections section`.

### Requirement: Layout breakpoints and input adaptations

The shell SHALL have no bottom bar and no side rail at any width: the Mehr button in the Ernährung header is the one navigation entry. On coarse pointers form controls SHALL be at least 16 px. Under reduced motion animations and transitions SHALL be cut to 0.01 ms.

#### Scenario: On-screen keyboard
- **WHEN** an on-screen keyboard shrinks the visible viewport on a touch-first device
- **THEN** the layout stays as it is: no bar sits at the bottom edge, and no field docks above the keyboard

Evidence: `public/styles.css` (width media queries, `hover: none` and `pointer: coarse` rules, `prefers-reduced-motion` rule); `public/shared.js::updateMobileViewportLayout`. Tests: `e2e/css-cascade.spec.js::visibility, chart variants and reduced motion override component styles`; `e2e/light-theme-controls.spec.js::@responsive inputs are at least 16px under coarse pointer and dialog actions share a font size`; `e2e/navigation.spec.js::@responsive the Ernährung header holds the Mehr button, no bar or rail exists and no panel has an outline after reload`.

### Requirement: Service-worker fetch rules

The worker SHALL answer a navigation from the network and keep the one shell copy under the key `/`. It SHALL answer with the cached shell when the network takes longer than 2500 ms, fails or returns status 500 or more. Versioned assets SHALL be cache-first; other GET requests SHALL be network-first and stored only when their path is precached. The manifest SHALL declare `id`, `start_url` and `scope` `/`, display `standalone`, language `de` and the four precached icons, one maskable.

#### Scenario: Proxy error page
- **WHEN** a navigation returns HTTP 502 and a cached shell exists
- **THEN** the cached shell is shown; without one the error response is shown

#### Scenario: Unknown path or OAuth return URL
- **WHEN** a navigation to `/?wahoo=connected` or an unknown path succeeds
- **THEN** no additional cache entry is created

#### Scenario: Unlisted file
- **WHEN** a same-origin GET for a file outside the precache list succeeds
- **THEN** it is not stored

Evidence: `public/service-worker.js` (`fetch` listener, `NAVIGATION_TIMEOUT_MS`, `CACHED_PATHS`, `VERSIONED_ASSETS`); `public/manifest.webmanifest`. Tests: `tests/service-worker-update.test.cjs::a server error on a navigation shows the cached app shell`; `tests/service-worker-update.test.cjs::navigations are cached under the app shell key only`; `tests/service-worker-update.test.cjs::only precached files are stored for other requests`; `e2e/service-worker-navigation.spec.js::@responsive unknown paths and OAuth return URLs add no navigation copies to the cache`; `tests/test_server_frontend.py::test_manifest_declares_any_and_maskable_icons_that_are_precached`.

### Requirement: Shared confirmation dialog

Destructive or discarding actions SHALL use one modal confirmation with a title that asks the question, a message that names the consequence, "Abbrechen" and an accept button named by a verb (no default title or label); `docs/view-catalogue.md` lists the texts per action. Closing the dialog in any way SHALL count as declined, and a newer confirmation SHALL decline a pending one.

#### Scenario: Reversible deletes act at once
- **WHEN** the athlete taps "Löschen" on a meal or an own product
- **THEN** it is removed at once, the undo line "Gelöscht: …" with "Rückgängig" shows at its place, and no question is asked; only a bulk or irreversible action (the removal from the product database, data deletion, logout) keeps its dialog

#### Scenario: Accent and danger buttons
- **WHEN** a dialog offers a save or a confirmation
- **THEN** the save and every accept are the accent button; only a confirmed destructive action fills red (`danger` on the call, for "Löschen", "Entfernen", "Ausmustern", "Zurücksetzen", "Verwerfen", "Trennen" and "Wiederherstellen"), and a "Löschen" outside a confirmation is the red-outlined `danger-button`

#### Scenario: Typed confirmation
- **WHEN** an action requires a confirmation text
- **THEN** the dialog shows "Tippe „<text>“ zur Bestätigung.", focuses the text field and keeps the accept button disabled until the input equals the text exactly

#### Scenario: Secondary action
- **WHEN** the dialog offers a secondary action such as a backup download
- **THEN** the accept button stays disabled while it runs, its failure is shown inside the dialog and the dialog stays open

#### Scenario: Default focus
- **WHEN** no text is required
- **THEN** the cancel button receives the initial focus

Evidence: `public/auth.js::requestConfirmation`; `public/auth.js::runConfirmationSecondaryAction`; `public/auth.js::settleConfirmation`. Tests: `e2e/privacy-delete.spec.js::local data deletion requires the exact confirmation text`; `tests/test_server_frontend.py::test_frontend_uses_accessible_confirmation_dialogs`.

### Requirement: One button concept

The client SHALL use words in dialogs and icons on rows and cards. In a dialog "Löschen" or "Entfernen" is the red-outlined `danger-button`, leftmost, then "Abbrechen", then the primary action. Every save and accept is the `push-button`, adding reads "+ {Objekt}", an undo is `message-undo` and a close glyph is one `icon-button`. Only deleting or removing data is outlined red.

#### Scenario: Dialog actions
- **WHEN** a dialog offers a delete, a cancel and a save
- **THEN** they read "Löschen" (red outline), "Abbrechen" and the green "Speichern" from the left

#### Scenario: Rows and cards
- **WHEN** a list row, card or editor row offers an edit or a delete
- **THEN** it is the pencil or the trash icon (`message-action`) with an accessible name that names the object ("Einheit löschen: …"), never a word or a ×/✕ glyph

#### Scenario: Guarded by a scan
- **WHEN** a button in `public/*.js` or `index.html` breaks one of these rules
- **THEN** `tests/button-concept.test.cjs` fails

Evidence: `tests/button-concept.test.cjs`.

### Requirement: Write buttons show their saving state

A button that sends a write SHALL show a spinner and the label "Speichert…", be `aria-busy` and disabled from the press until the answer arrives, and then return to its own label. The login button, the provider connection save and the chat send keep their own progress.

#### Scenario: Second press during a save
- **WHEN** the athlete presses a save button again while its write runs
- **THEN** no second request is sent, and after the answer the button shows its label and any error text as before

Evidence: `public/components.js::setSaving`. Tests: `e2e/save-spinner.spec.js`.

### Requirement: Toast timing and roles

A status toast SHALL be a polite `status` shown for 3 seconds. An error toast SHALL be an assertive `alert` shown for 8 seconds with a close button named "Meldung schließen". The session-ended message SHALL never be shown as a toast, because the login dialog already states it.

#### Scenario: Session ends during a request
- **WHEN** a request is aborted because the session ended
- **THEN** no toast appears

Evidence: `public/shared.js::toast`; `public/shared.js::sessionEndedError`. Tests: `tests/frontend-failure-paths.test.cjs::the session-ended abort is German, marked, and never toasted`; `e2e/status-strip.spec.js::@responsive a toast sits at the bottom edge of the screen`.

### Requirement: Display formats

The client SHALL format numbers, dates and times for `de-DE`: numbers with at most one fraction digit unless a view states otherwise, distances in km with exactly one decimal, durations in words ("45 min", "1 h 15 min"), clock times (pace, laps, forecasts) as "m:ss" or "h:mm:ss", a calendar day key without shifting the day, and relative days as "Heute", "Morgen", "Gestern", "in N Tagen" and "vor N Tagen".

#### Scenario: Today
- **WHEN** a view needs today's date
- **THEN** it is the calendar day of the profile time zone, else of the browser

Evidence: `public/format.js` (`number`, `distance`, `duration`, `clock`, `relativeDay`); `public/views.js::timezoneDateKey`. Tests: `tests/format.test.cjs::duration uses minutes under one hour and h:mm h from one hour`.

### Requirement: One spelling per value

The client SHALL spell each kind of value one way: a pace as "m:ss /km", a speed as "N,N km/h", a percentage with a space before the sign, a negative number with the minus sign "−" and never as a signed zero, a count with the singular for exactly one, and a timestamp without seconds.

#### Scenario: Views of the fixture
- **WHEN** a main view of the demo fixture is shown
- **THEN** its text has no decimal point, no hyphen as minus sign, no percent sign without a space, no plural after one and no timestamp with seconds

Evidence: `public/format.js` (`number`, `percent`, `signed`, `plural`, `speed`, `pace`); `e2e/contrast-sweep.spec.js::expectTextFormats`. Tests: `tests/format.test.cjs::negative values take the minus sign and a value that rounds to zero carries none (#3933)`; `tests/format.test.cjs::percent, speed and pace have one spelling each (#3933)`; `tests/format.test.cjs::plural names exactly one in the singular, a fraction in the plural (#3933)`.

### Requirement: Operations area details

Betrieb & Diagnose SHALL read the newest 250 log entries and show each as "[time] LEVEL event: message {context}". Downloads SHALL use a 130-second deadline and the names `pacecraft-server-logs-<date>.jsonl`, `pacecraft-diagnostics-<date>.json`, `pacecraft-export-<date>.zip` and `pacecraft-database-<date>.backup`. The area SHALL offer no change-history view; undo is offered on receipts only.

#### Scenario: Release changes
- **WHEN** Betrieb & Diagnose opens and the image carries `/changelog.json`
- **THEN** the version line becomes an open "Version … · Änderungen" section: the running release's changes under "Neu" (feat), "Verbessert" (perf, except a tooling scope: hooks, tooling, ci, e2e, build, scripts) and "Behoben" (fix), the rest in a collapsed "Technik (n)", each as "scope: subject" without type and pull request number, and every older release as a collapsed "Version x.y.z" inside a collapsed "Frühere Versionen (n)"; the file is read once from the app's own server, never from GitHub, not precached, and shown as plain text; without the file the plain version line stays

#### Scenario: GPS tracks
- **WHEN** "GPS-Spuren speichern" is switched
- **THEN** the setting is saved at once and reverted on failure; "GPS-Spuren löschen (N)" appears only while storage is off and asks for the confirmation text the server supplies

#### Scenario: Privacy deletion result
- **WHEN** the deletion succeeded
- **THEN** a failed Wahoo revocation is named, and so are recovery copies, automatic backups and server log files that could not be removed

Evidence: `public/views.js::renderReleaseChangelog`, `public/views.js::releaseChangeGroups`, `e2e/navigation.spec.js::@responsive Betrieb & Diagnose lists the release changes from the image as plain text, a build without them keeps the version line`, `tests/copy-labels.test.cjs::release changes are grouped as Neu, Verbessert, Behoben and the rest, without type and pull request number`; `public/diagnostics.js::loadLogs`; `public/diagnostics.js::formatLogEntry`; `public/diagnostics.js::downloadServerLogs`; `public/settings.js::downloadDatabaseBackup`; `public/settings.js::saveGpsTracks`; `public/settings.js::deleteGpsTracks`; `public/settings.js::deletePrivacyData`. Tests: `e2e/downloads.spec.js::settings and diagnostics downloads carry the Pacecraft name`; `e2e/history-undo.spec.js::history panel is absent while diagnosis and logs remain available`.
