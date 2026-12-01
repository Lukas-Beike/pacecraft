## Why

The athlete decided on 2026-12-01 (#4432) that the MCP "Vollzugriff" (`full`)
scope also allows the four things it still excludes. This deliberately reverses
the exclusions of 2026-11-30 (#4402):

1. deletes and archives;
2. illness decisions;
3. a competition sync with races beyond 28 days;
4. syncs outside the today-to-+28-days window.

"Lesen" and "Schreiben" stay unchanged. This relaxes guards for one scope, so
the design gets an independent security review before any code, and each code
PR gets its own review.

## What Changes

- **Deletes and archives** (no daily cap, athlete 2026-12-01) of plan units, library entries, plans, meals, meal
  templates and competitions. The full scope is allowed to delete or archive
  these record kinds and nothing else.
  - Each such call runs in its own MCP turn, after a snapshot of the rows it
    touches, so its undo is all-or-nothing.
  - No daily cap; the domain budgets of #4401 still apply. The illness sync to
    Intervals.icu is allowed as a bounded remote sync (athlete 2026-12-01).
  - Receipt and push name the counts.
  - Body entries, skinfolds, zones, activity sessions and activity feedback
    stay excluded.
- **Illness decisions**, only with an explicit `illness_action` argument naming
  the action:
  - override a blocking `illness_hard` finding on a plan write;
  - end or shorten a reported illness in a check-in;
  - end an approved illness pause, or approve the illness-return stage, in a
    replan apply.

  All illness actions share one cap of 3 per rolling 24 hours. The server
  derives the effect and refuses a mismatch. Each always sends a push naming
  the action and dates, and records a change-history entry with the MCP source.
- **Competition sync:** the complete manifest, races beyond 28 days included.
  The deletion limit stays at 14.
- **Plan syncs and Garmin pushes** have no date window any more, and the
  server-added leftovers have none either. Kept:
  - the per-sync deletion limits (14 for Intervals.icu, 7 for Garmin);
  - the scopes `created` and `selected` only;
  - the 4 + 4 daily caps;
  - the counts in the receipt and the push.
- **AGENTS.md:** the named #4389/#4402 exception is rewritten word-neutrally
  for #4432.

Unchanged and still excluded:
- full resync;
- connection checks;
- Wahoo workout writes;
- sync-conflict resolution;
- undo previews;
- web search;
- profile, zone and equipment tools;
- the local data purge;
- deleting MCP credentials over MCP.

## Capabilities

### Modified Capabilities

- `mcp-desktop-interface`: deletes and archives, illness actions, and syncs
  without the window.
- `coach-tool-authority`: the full authority confirms the named deletes,
  archives and illness actions.

## Impact

- `backend/coach/write_gate.py`: `MCP_FULL_ALLOWED` gains a DELETE kind and an
  ILLNESS kind.
- `backend/coach/tool_specs.py`: `MCP_FULL` on the named delete tools.
- `backend/coach/mcp_writes.py`: the delete and illness caps, an own turn for
  deletes, and the push.
- `backend/coach/mcp_snapshots.py`: snapshots of the nutrition and
  competition rows.
- `backend/coach/proposal_creation.py`: the window is removed for a full
  credential's syncs.
- `backend/coach/adaptive_apply.py`, `backend/planning/plan_guard_service.py`
  and the check-in path: the illness actions.
- `AGENTS.md`, `docs/setup.md`, specs and tests.

There is no schema change.
