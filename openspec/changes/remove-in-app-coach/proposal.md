## Why

The athlete decided on 2026-11-30 (#4404, epic #4403) to remove the in-app
Coach now: coaching runs only in the athlete's MCP client, and Pacecraft stays
fully usable on its own, without any Coach. The in-app model path (two provider
clients, model selection, the durable chat turn machinery, unattended turns) is
the largest legacy area of the code base and duplicates what the MCP client
now does.

## What Changes

- **BREAKING** The Coach tab, composer, chat streaming, quick actions, the
  "Mit Coach besprechen" buttons and the chat HTTP endpoints are removed. The
  app opens on the Kalender.
- **BREAKING** The OpenAI Responses and Anthropic Messages clients, model and
  thinking-level selection, service tier, API-key settings, usage and cost
  tracking and the provider part of diagnostics are removed. `OPENAI_*` and
  `ANTHROPIC_*` variables are ignored.
- **BREAKING** The automatic morning check-in and automatic session analysis
  (#4274/#4275) are dropped without replacement (athlete decision 1); the Coach
  answer push notification goes with them.
- The Coach worker, job queue, conversation state, clarification, action
  proposals (chat confirmation cards) and the live model evaluation are removed.
- Every function that today is reachable only through the Coach gets a UI path
  or is dropped by an explicit athlete decision (athlete decision 2 and the
  #4404 acceptance criterion); a generated parity check keeps it so.
- Stored in-app conversations, messages and provider state are deleted once,
  by a one-time removal stage without a schema change (named data-preservation
  exception, athlete decision 3, #4404). Receipts, change history and undo data
  stay.
- What stays is the MCP core: tool schemas and handlers, write gate, receipts,
  undo, change history, playbooks, prompt and skills source, and the context
  builder as the MCP context source, with its source labels and untrusted-data
  marking.
- AGENTS.md, README and the docs are rewritten for MCP-only coaching without
  growing their word count.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-selection-and-usage`: every requirement is removed.
- `coach-conversation`: every requirement is removed.
- `notifications`: the Coach answer event and the Coach deep links go.
- `mcp-desktop-interface`: the Coach texts and context builder become MCP-owned
  sources; no in-app model exists.
- `backup-restore-and-privacy`: the one-time removal of retired Coach
  conversation data, also on a restored older backup; the export loses
  `messages.jsonl`.

## Impact

- Code: 37 of the 80 modules in `backend/coach/` go and 16 are trimmed; 14
  model modules in `backend/providers/`, seven `backend/http_api/` modules and
  `public/coach.js` go; about 36 600 lines in all, of them about 22 200 in
  tests. The UI paths add routes and views (G1–G11). The per-file map is in
  `design.md`.
- APIs: `/api/chat/*`, `/api/coach/*`, `/api/settings/model`,
  `/api/settings/thinking-level`, `/api/settings/service-tier`,
  `/api/settings/automatic-turns`, `/api/usage` and the OpenAI and Anthropic
  credential fields go.
- Data: no schema change; the `messages` table stays empty, and nine Coach kv
  key groups go. Backups follow their normal rotation.
- Dependencies: none (both clients are stdlib HTTP).
- Order: no code before MCP slice 2 (#4397, lane L62) is merged; it touches
  the Coach tool round that this change cuts.
