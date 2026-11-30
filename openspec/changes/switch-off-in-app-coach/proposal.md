## Why

The athlete decided on 2026-11-30 (#4404, epic #4403 phase 1) to switch the
in-app Coach off now, reversibly, and to remove its code and data only at the
end (phases 6 and 7, change `remove-in-app-coach`). Coaching runs in the
athlete's MCP client; the app must make no model provider call while the
Coach is off.

## What Changes

- New configuration `IN_APP_COACH` (`off` by default, `on` restores the
  in-app Coach after a restart). Nothing is deleted, migrated or rewritten by
  either value.
- With the Coach off:
  - no request reaches OpenAI or Anthropic from any path: chat, the Coach
    worker, the impact classifier, the label photo, the web search, the
    connection checks;
  - the Coach worker does not start, and automatic turns are not queued;
  - the chat, Coach-action, model-setting and model-credential routes answer
    409 `coach_off`;
  - the Coach tab, Mehr › Coach & Modell, the OpenAI and Claude cards, the
    automatic-turn switches, quick actions and every "Mit Coach besprechen"
    button are hidden; the app opens on the Kalender;
  - "Morgenwerte" and "Neue Einheit" are sent at once again, because no
    automatic turn can replace them.
- Stored conversations, keys, model choices, usage and drafts stay untouched,
  so `IN_APP_COACH=on` brings everything back.
- The MCP endpoint, its tools, receipts and undo are unaffected.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `coach-conversation`: CC16, the configuration switch.
- `model-selection-and-usage`: MU18, no provider call while the Coach is off.

## Impact

- Code:
  - `backend/config.py`, `server.py` (worker start, model transport, scheduler);
  - `backend/http_api/bootstrap_state.py` and the chat, Coach, settings and
    credential routes (one shared guard);
  - `backend/push/checks.py`, `backend/providers/connection_check_probes.py`,
    `backend/diagnostics/report.py`;
  - in `public/`: `navigation.js`, `app.js`, `plan-views.js`, `nutrition.js`,
    `provider-connections.js`, `notifications.js`, `views.js`.
- About +350 production and +450 test lines; no line is removed.
- No schema change, dependency or Docker change.
- Docs: `docs/configuration.md`, the README environment table (word-neutral),
  `docs/features.md`.
- Gate: after #4397 merges.
