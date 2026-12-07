## Why

The athlete decided on 2026-11-30 (#4404, epic #4403, rewritten after a Fable
concept review) that coaching runs only in the athlete's MCP client and that
the app stays fully usable without any Coach. Phase 1 switches the in-app
Coach off (change `switch-off-in-app-coach`); this change designs the rest:
UI parity (phase 4), code removal (phase 6) and data deletion (phase 7).

## What Changes

- Phase 4: every function that is reachable only through the Coach gets a UI
  path (G1–G24), or the athlete drops it explicitly. This covers approvals
  outside the chat, #4307, the generative functions and the analysis facts.
  The parity check is re-keyed to the MCP surface and rejects any
  MCP-only function.
- Phase 6, **BREAKING**:
  - The chat UI, the Coach worker, automations, the Coach push and both
    provider clients are removed, together with model selection, usage, the
    API-key settings and the live eval.
  - The write gate keeps one authority model, the MCP credential scope. The
    classifier and the message guards go.
  - AGENTS.md and README are rewritten without growing.
  - Scheduled client runs use a "Lesend" credential only.
- Phase 7, **BREAKING**: a schema migration of its own deletes the stored
  messages, attachments, provider state and usage, with no export. Receipts,
  change history and plan artifacts stay.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-selection-and-usage`: done and archived with phase 6 (MU1 to MU3,
  MU5, MU16 to MU18 with the change `remove-coach-routes-and-worker`; MU4 and
  MU6 to MU15 with the change `remove-model-providers`, which retired the
  capability).
- `coach-conversation`: done and archived with the routes and worker slice
  (change `remove-coach-routes-and-worker`).
- `notifications`, `mcp-desktop-interface` (MD22) and the chat-UI requirements
  of `web-pwa-and-accessibility`: done and archived with the first slice of
  phase 6 (change `remove-coach-chat-ui`).
- `backup-restore-and-privacy`: BR-R1, the deletion migration (phase 7); the
  privacy export, purge and diagnostics requirements that name OpenAI or the
  chat are changed in phase 6.
- Phase 6 also changes, each in the PR that removes the code (their deltas are
  written there, against the specs as they stand then):
  - `web-pwa-and-accessibility`: four-tab navigation, unknown hashes resolve
    to `#plan/overview`, manifest name without "AI Coach", no OpenAI-key or
    Coach-error notices in the status strip, no Coach messages in the outbox,
    no composer requirements;
  - `runtime-and-configuration`, `authentication-and-http`,
    `provider-connections`, `diagnostics-and-observability`: the OpenAI and
    Anthropic settings, routes, credential fields, connection probes and
    diagnostics sections go (done in place with the providers slice, change
    `remove-model-providers`), and so do `IN_APP_COACH` and the CC16/MU18
    switch requirements;
  - `nutrition-photo-analysis`: removed or kept per the athlete's G13 decision;
  - `coach-tool-authority`: the classifier and the in-app turn authority go,
    leaving the MCP credential scope as the one authority (D2).

## Impact

- Code:
  - Phase 4 adds routes and views: about +1,100 production and +900 test
    lines.
  - Phase 6 removes about 34 of the 82 modules in `backend/coach/` and trims
    about 17 (re-derived per PR).
    It also removes 14 model modules in `backend/providers/`, seven
    `backend/http_api/` modules and `public/coach.js`, about 36,600 lines in
    all, of which about 22,200 are tests.
  - Phase 7 adds one migration step.
- APIs: phase 6 removes `/api/chat/*`, `/api/coach/*`, the model, tier,
  thinking-level and automatic-turn settings routes, `/api/context-preview`
  (or moves it, G16) and the OpenAI and Anthropic credential fields.
- Data: phase 7 adds the next schema version, with full baseline evidence and
  a Fable review.
- Dependencies: none, because both model clients are stdlib HTTP.
- Order:
  - Phase 6 starts after #4401, #4402, UI parity and the use period.
  - Phase 7 comes last.
  - Each phase creates its own implementation change from this design. This
    change is archived with the phase 7 PR.
