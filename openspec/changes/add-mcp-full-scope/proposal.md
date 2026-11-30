## Why

The athlete decided on 2026-11-30 (#4402) that an MCP client may run bulk and
whole-plan changes, approvals and syncs directly, without an in-app
confirmation, when the athlete asks for it in the client chat. "Lesen" and
"Schreiben" (#4389) cannot do that: an MCP call has no stored athlete message,
so every guard keyed on the athlete's own words stays closed. The athlete
accepts that the server cannot see the athlete's message and trusts the client
for this one scope. Epic #4403 (phase 3) makes the scope standing, with no
arming window, and keeps the illness override in the app.

This change relaxes Coach guards for one explicit credential scope. It needs an
independent security review of this design before any code, and a fresh
security review of the code before merge.

## What Changes

- **New scope.** A third credential scope, `full` ("Vollzugriff"), next to
  `read` and `read_write`:
  - at most one full credential exists at a time;
  - it is created only with `APP_PASSWORD` re-entry and an explicit
    confirmation;
  - it is shown with its own marked chip;
  - it is bound to one client address (/32) given at creation;
  - it expires after 30 idle days and is never upgraded in place.
- **Added tools.** A full credential adds these tools to the `read_write`
  surface:
  - the whole-plan tools `stage_training_plan`, `commit_training_plan`,
    `replace_training_plan` and `apply_training_changes`;
  - `preview_adaptive_replan` and `apply_adaptive_replan`;
  - `start_intervals_plan_sync`, `sync_competitions` and
    `push_strength_to_garmin` (send and remove);
  - `start_provider_refresh`, normal refresh only.
- **Authority.** The MCP full authority confirms planning bulk and whole-plan
  impact, approvals of the latest preview it names, the Intervals.icu sync and
  Garmin send/remove. It never confirms a delete or an archive, in any domain.
- **Illness override.** It stays in the app: no MCP scope can override an
  `illness_hard` finding.
- **Undo snapshot.** Before each bulk or whole-plan call, the server stores an
  undo snapshot of the affected plan, so the MCP turn's undo restores it
  completely.
- **Allowlist.** An explicit allowlist inside `check_write` (deny matrix
  generated from `TOOL_SPECS`); every full-scope call through the write lock
  with scope and peer re-check; `remote_write` forced off outside the three
  sync tools.
- **Caps.** Rolling 24 hours, persisted in `mcp_write_state`, reserved before
  the call or job runs and never refunded for remote calls: 3 bulk operations,
  3 approvals, 4 remote syncs, 4 refreshes. The 25 writes per turn and the
  per-domain budgets of #4401 stay.
- **Bounded syncs.** `created` or `selected` only, today to today+28 days, at
  most 14 remote deletions; Garmin removal of at most 7 own future workouts.
- **Illness.** An MCP check-in never clears or shortens a reported illness, and
  an MCP replan apply never ends an approved illness pause.
- **Visibility.**
  - Every full-scope action appears in "Änderungen über MCP" with its receipt
    and a "Vollzugriff" mark.
  - While a full credential exists, an always-on informational push goes out
    for syncs, approvals, bulk calls, cap hits and wrong-peer attempts.
  - Undo works where the in-app Coach's undo works.
- **AGENTS.md.** A named exception (word-neutral) that also names the Remote
  Control path.
- **Docs.**
  - full scope only for a trusted client;
  - the container image pinned by digest;
  - egress restricted where feasible;
  - two-factor login on the Claude account.

Out of scope:
- deletes and archives of any kind;
- the illness override;
- a full resync;
- connection checks;
- Wahoo workout writes;
- sync-conflict resolution;
- undo previews;
- web search;
- profile, zone and equipment tools.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `mcp-desktop-interface`: the full credential scope, its binding, surface,
  caps, visibility and docs.
- `coach-tool-authority`: the MCP full authority.

## Impact

- `backend/coach/mcp_credentials.py`, `backend/http_api/mcp.py`: the scope, the
  one-full rule, the client address binding and the idle expiry.
- `backend/coach/write_gate.py`, `backend/coach/turn_write_gate.py`: the full
  authority.
- `backend/coach/tool_specs.py`: an `MCP_FULL` scope on the listed tools.
- `backend/coach/mcp_writes.py`: the caps, the undo snapshot, the envelope for
  remote tools, and the notifications.
- `backend/coach/adaptive_apply.py`: the MCP approval binding.
- `backend/coach/mcp_surface.py`: the tool list and the MCP note.
- `public/provider-connections.js`, `public/index.html`: the scope chip, the
  address field and the create confirmation.
- `backend/push/`: an informational event type.
- `AGENTS.md`, `README.md`, `docs/setup.md`, the specs and tests.

There is no schema change. The caps live in the existing KV key, and the
snapshot lives on the existing `coach_commands` receipt.
