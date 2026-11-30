# Proposal

## Why

Slice 1 of #4389 (PR #4391) gave MCP clients read access to the Coach. The athlete wants to log meals, give session feedback and create or edit single future plan units from the MCP client too (athlete decision 2026-11-30). The accepted design and its security review are in PR #4390 (closed as superseded by #4391; the design text is in its history). This change implements that design's write part under the Coach's own write gate.

## What Changes

- **MCP authority (CA20):** `TurnAuthority` gains `mcp_origin`. An MCP call is never `athlete_started` and has no classifier, so every guard keyed on the athlete's own words fails closed. `check_write` admits an MCP call only for an offered local write without delete or bulk impact, within the MCP budgets.
- **Write surface:** tools with `ToolSpec.mcp == "read_write"` are offered only to `read_write` credentials:
  - nutrition: diary entries, meal templates and products;
  - sessions: feedback and confirmation;
  - planning: single future units, through patches, the library and templates, and plan metadata edits;
  - competitions, check-ins, and local body entries.

  `lookup_food` and `calculate_food_nutrition` are limited to 30 calls per hour across all credentials, and a normal `start_provider_refresh` to 12 jobs per hour. Delete, whole-plan, approval, remote, control and web-search tools stay excluded.
- **One MCP turn:**
  - One server-owned turn is shared by all credentials. It is a `coach_commands` row with `client_turn_id` `mcp:<uuid>` and intent `mcp_turn`.
  - It opens with a write and closes after 30 minutes without one, or when its whole-turn undo runs in the app.
  - Within a turn the Coach's own limits apply: 25 writes, 7 counted records, the per-tool bulk thresholds and effect-key replay.
  - A daily budget of 25 writes and 15 counted records applies across all turns.
- **Provenance:** MCP writes stamp `change_history.source` as `mcp:<credential id>`. History reads show them as "via MCP (<name>)", and the Coach's source policy treats text written via MCP as untrusted data.
- **Body entries:** over MCP they are saved locally only. No Garmin or Wahoo write follows, because the named exceptions #3403 and #3559 cover the athlete's own entry, not an MCP client.
- **Receipts and undo:** every write result carries `receipt: {mcp_turn_id, labels, undoable}`. The MCP card lists the recent MCP turns with their change labels and, when every write is fully tracked, a whole-turn undo; it needs a mockup choice first.
- **AGENTS.md:** a named exception for MCP writes, added word-neutrally. Each trimmed sentence is listed in the PR.

Not changed: deletes, archives, bulk and whole-plan changes, remote writes and provider pushes stay app-only until the confirmation stage.

## Capabilities

### Modified Capabilities
- `mcp-desktop-interface`: MCP writes, budgets, turns, receipts and undo (MD4, MD5, MD12, MD10 modified).
- `coach-tool-authority`: CA20, the MCP origin authority.

## Impact

- `backend/coach/write_gate.py`, `backend/coach/turn_write_gate.py`, `backend/coach/tool_specs.py`, `backend/coach/mcp_surface.py`, a new MCP write executor in `backend/coach/`, `backend/coach/tool_wiring.py` (local-only body entries), and the history projection.
- The MCP card, docs and tests. No schema change, and no new dependency.
