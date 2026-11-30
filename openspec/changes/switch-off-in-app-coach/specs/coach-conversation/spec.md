## ADDED Requirements

### Requirement: CC16 The in-app Coach is switched off by configuration
The in-app Coach SHALL run only with `IN_APP_COACH=on`; the default is off (athlete 2026-11-30, #4404). While it is off, no Coach worker runs, no automatic turn is queued, the chat, Coach-action and model-setting routes answer 409 `coach_off` after authentication and CSRF, and the UI shows no Coach surface. Neither value deletes, migrates or rewrites stored data.

#### Scenario: Default off
- **WHEN** the server starts without `IN_APP_COACH`
- **THEN** the Coach worker is not started, the scheduler queues no automatic turn, `GET /api/bootstrap` reports `coach.in_app` false without messages, quick actions, model or usage, and the app opens on `#plan/overview` with the tabs Kalender, Analyse, Ernährung and Mehr

#### Scenario: Routes refuse while off
- **WHEN** an authenticated request with a valid CSRF token calls a chat, Coach-action, model-setting or context-preview route, or saves an OpenAI or Anthropic credential field, while the Coach is off
- **THEN** it answers 409 with reason `coach_off` and changes nothing; a request without a session or CSRF token fails exactly as before

#### Scenario: Past turns and MCP keep working
- **WHEN** the Coach is off
- **THEN** the change history, per-change undo, whole-turn undo of earlier Coach turns, `/mcp` and "Änderungen über MCP" work unchanged

#### Scenario: Queued turns end once
- **WHEN** the first start with the Coach off finds a queued or running in-app turn
- **THEN** the turn ends with the existing interrupted outcome, its receipt and tracked changes stay, and a content-free log line names the count

#### Scenario: Reversible
- **WHEN** the athlete sets `IN_APP_COACH=on` and restarts after a period with the Coach off
- **THEN** messages, attachments, model choices, automatic-turn settings, stored keys, usage, receipts and staged drafts are byte-identical to before the switch, and the Coach works as before

#### Scenario: Notifications without automatic turns
- **WHEN** the Coach is off and the stored automatic-turn setting is on
- **THEN** "Morgenwerte" and "Neue Einheit" are sent at once, as without automatic turns, and the "Coach" notification type is hidden

#### Scenario: Calendar conflict
- **WHEN** a planned unit shows a calendar conflict hint while the Coach is off
- **THEN** its action is "Verschieben", which opens the unit's day strip, instead of "Mit Coach besprechen"

Evidence:
- `backend/config.py` (`_env_bool`)
- `backend/push/checks.py` (`_events`)
- `backend/sync/scheduler_wiring.py` (automatic turns)
- `public/plan-views.js` (`plannedConflict`)
- `server.py` (`COACH_JOB_WORKER.start`)
