# notifications Specification

## Purpose

Describe the Web Push notifications to the athlete's phone (#3914): subscription, server-side once-only delivery of lock-screen safe messages, and the service worker that shows them while the app is closed. Safe shell interaction is in `web-pwa-and-accessibility`; session/cache invalidation is in `view-refresh-and-client-state`. Real-device delivery is verified on the athlete's phone after release, not in tests.

## Requirements

### Requirement: Push is opt-in and limited to supported browsers
The client SHALL subscribe to Web Push only after the athlete activates the enable control and grants permission, and SHALL show whether push is active, blocked, unsupported or not enabled. The server SHALL accept only Chrome (FCM) and Firefox (Mozilla autopush) push endpoints over https.

#### Scenario: Athlete enables notifications
- **WHEN** the athlete selects "Benachrichtigungen aktivieren" and grants permission
- **THEN** the browser subscribes with the server's public VAPID key, the server stores the subscription, and the status reads "Aktiv" with the button "Benachrichtigungen ausschalten"

#### Scenario: Per-type switches
- **WHEN** push is active on this device in Mehr › App
- **THEN** one switch per type follows the row (label left, switch right, all on by default), and switching one saves it through `POST /api/push/preferences`; a failed save turns the switch back

#### Scenario: Athlete turns notifications off
- **WHEN** the athlete selects "Benachrichtigungen ausschalten"
- **THEN** the server removes that device's subscription and the browser unsubscribes

#### Scenario: Unsupported or refused push service
- **WHEN** the browser has no Push API, or the server refuses its push service
- **THEN** the status reads "Von diesem Browser nicht unterstützt" or the refusal is shown, the browser keeps no subscription, and the rest of the app remains usable

#### Scenario: App start
- **WHEN** the app starts with a browser subscription and granted permission
- **THEN** the subscription is sent to the server again (keeping when the device first subscribed), so a server that lost it receives it

#### Scenario: Ordinary state render
- **WHEN** state is rendered without an enable action
- **THEN** no permission prompt is raised automatically

Evidence: `public/notifications.js::enablePush`, `public/notifications.js::disablePush`, `public/notifications.js::renderNotificationStatus`, `backend/push/web_push.py::supported_endpoint`, `backend/http_api/push.py:PushRoutes`; `tests/service-worker-update.test.cjs::enabling push subscribes with the server key and stores the subscription`, `tests/service-worker-update.test.cjs::a subscription the server refuses is removed from the browser`, `tests/service-worker-update.test.cjs::each app start sends the browser's subscription to the server again`, `tests/test_push.py::test_only_chrome_and_firefox_push_services_are_accepted`.

### Requirement: Keys and subscriptions stay server-side
The server SHALL generate the VAPID key pair once, keep the private key and the subscriptions in the encrypted database, exclude both from export and diagnostics, encrypt every payload for the subscribing browser (RFC 8291) and sign each request with VAPID (RFC 8292). Logs and diagnostics SHALL hold counts and statuses only, never keys or endpoints.

#### Scenario: Diagnostics
- **WHEN** diagnostics are read
- **THEN** `push_notifications` holds the number of subscribed devices and sent/failed counts per type

#### Scenario: Expired subscription
- **WHEN** the push service answers 404 or 410
- **THEN** the subscription is removed and the failure is counted without logging the endpoint

Evidence: `backend/push/service.py:PushService`, `backend/push/service.py::diagnostics`, `backend/provider_credentials.py:CREDENTIAL_KV_KEYS`; `tests/test_push.py::test_payload_encryption_matches_the_rfc_8291_example`, `tests/test_push.py::test_vapid_token_is_an_es256_jwt_for_the_endpoint_origin`, `tests/test_push.py::test_a_gone_subscription_is_removed_and_the_log_names_no_endpoint`.

### Requirement: Each event is sent once, lock-screen safe, per-type switchable
The server SHALL send each event key at most once, only to subscribed devices, only for types switched on (all on by default) and only between 07:00 and 22:00 athlete-local time; an event found at night waits; a switched-off type's event is recorded as handled. Bodies SHALL carry no names, values, places, provider error text or coaching content. Only provider problem, server backup and MCP action exist (F5, #4866).

#### Scenario: Delivery
- **WHEN** a claimed event reaches no device (no answer, 5xx or 429)
- **THEN** it is tried again on the next check; each notification has its own tag, and the network calls run outside the maintenance gate

#### Scenario: Provider problem
- **WHEN** a Garmin sign-in expires, or an area fails three refreshes in a row, after the subscription
- **THEN** one "Anbindung braucht Aufmerksamkeit" notification per provider and streak opens `#more/connections`

#### Scenario: Server attention
- **WHEN** the automatic backup failed since its newest copy, the newest copy is over 36 hours old (a missed night), or the data directory has under 1 GiB free
- **THEN** one "Server" notification per problem and day opens `#more/operations`

#### Scenario: MCP action
- **WHEN** a Schreibend MCP credential makes a bulk change, a named delete, or is refused from a wrong peer
- **THEN** one informational "MCP" notification names the counts and opens `#more/connections`; it has no switch and no nutrition or body reminder exists

#### Scenario: Retired types
- **WHEN** a device subscribed under an earlier release and its stored preferences still name a retired type (Coach answer, plan, check-in, session, record, weather, competition and similar)
- **THEN** that type is ignored and every current type keeps its switch

#### Scenario: A push while the app is open
- **WHEN** any push arrives while an app window is visible and focused
- **THEN** the service worker shows it as before; no push kind is held back by route

Evidence: `backend/push/checks.py:provider_problems`, `backend/push/service.py:TYPES`, `backend/push/service.py:mcp_action`; `tests/test_push.py`.

### Requirement: The service worker shows push messages and opens their screen
The service worker SHALL show each push message with its title, body and tag, accept only an in-app `#route` as its target, and on a tap focus an open app window on that route or open the app there.

#### Scenario: Notification clicked
- **WHEN** the athlete taps a displayed notification
- **THEN** it closes and the app opens on the notification's screen

Evidence: `public/service-worker.js` (push and notificationclick listeners); `tests/service-worker-update.test.cjs::a push message shows its lock-screen text and keeps only an app route`, `tests/service-worker-update.test.cjs::tapping a notification opens its screen in the open app or a new window`.
