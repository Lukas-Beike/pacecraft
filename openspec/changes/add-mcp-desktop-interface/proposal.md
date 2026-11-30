# Proposal

## Why

The athlete wants to coach with an MCP client such as Claude Desktop or Claude
Code on their Claude
subscription instead of paying API usage for the in-app Coach (#4389). Claude
Desktop reaches local tools through the Model Context Protocol (MCP). Pacecraft
stays on the trusted LAN / private VPN: a claude.ai or phone-app connector would
need public reachability and was not chosen (athlete decision 1, 2026-11-30).
The design does not depend on Tailscale: clients reach the app by its LAN
address or its tailnet name, whichever the athlete uses, never a public one.

## What Changes

- Generic MCP (athlete, 2026-11-30): any MCP client may connect; Claude
  Desktop, Claude Code and a container are tested examples. MCP revision
  2026-07-28 (stateless, `server/discover`), dual-era for legacy `initialize`
  clients. Security never relies on a client's per-call approval.
- Skills through the official extension `io.modelcontextprotocol/skills`
  (`skills/list`, `skills/get`, `skill://` resources with digests), generated
  from the Coach's playbooks; prompts and `get_coaching_playbook` stay as the
  fallback.
- A private-network-only MCP endpoint `POST /mcp` in the existing app server (MCP
  streamable HTTP, JSON responses only), plus a stdlib-only stdio bridge script
  for Claude Desktop and Claude Code on the athlete's computer.
- A second client setup for coaching from the phone: a locked-down Claude Code
  session in a dedicated folder on a machine in the athlete's private network
  (a LAN VM that may also host development work), reached through Claude Code
  Remote Control (only the Pacecraft MCP tools; no shell, files, web or other
  MCP servers; credential readable only by that session, ideally a separate OS
  user). The preferred isolation is a headless Claude Code CLI in its own
  Docker container (docs and an example compose file only; no CI image).
  Cloud sessions cannot reach the private network and are out of scope.
- A dedicated MCP credential: created in Settings after APP_PASSWORD re-entry,
  shown once, stored only as an HMAC digest keyed by APP_PASSWORD in the
  encrypted database, expiring after 90 unused days, scoped
  `read` or `read_write`, revocable, and accepted on `/mcp` only. The login
  session cookie and CSRF token are neither accepted nor issued on `/mcp`.
- The MCP tool surface is a filtered view of the existing Coach dialogue tool
  catalog: same names, schemas, handlers, gate, plan guard and receipts. The
  only schema difference is the `_request` envelope, whose provenance and remote
  fields the server fills.
- Guard mapping: an MCP call carries no stored athlete message, so every guard
  that depends on the athlete's own words or on the impact classifier fails
  closed. Deletes, archives, whole-plan commits/replacements, bulk changes,
  every remote write (Intervals.icu sync, Garmin push), adaptive-replan approval
  and undo previews stay in the Pacecraft app; body entries over MCP are saved
  locally without the Garmin/Wahoo push. Only tools with a reviewed MCP scope
  are offered. A later, separate stage adds an in-app confirmation for these
  effects (athlete decision 2026-11-30).
- One MCP turn for all credentials with the Coach's turn bounds plus a daily
  write and record budget; MCP writes are tagged `mcp` in the history.
- Per-request logging with tool names and outcomes, without bodies; rate limits
  per credential and per client address; counts in diagnostics.
- Delivery in two slices after the design review: slice 1 read tools, the
  credential and the setup docs; slice 2 the local write tools under the gate.

Not changed: unattended turns (morning check-in, session analysis) keep the
configured API provider; the in-app Coach, its guards and its API usage are
unchanged; no Tailscale Funnel or other public exposure; no schema change.

## Capabilities

### New Capabilities
- `mcp-desktop-interface`: the private-network-only MCP endpoint, its credential, the
  tool surface derived from the Coach catalog, the guard-tier mapping, logging,
  limits and the desktop bridge.

### Modified Capabilities

- `coach-tool-authority`: CA20 adds the MCP origin authority (named exception,
  athlete decision 2026-11-30, #4389); existing CA requirements are unchanged.
  Session and CSRF requirements stay as they are.

## Impact

- New: `backend/coach/mcp_surface.py` (tool surface, playbooks, skills; MCP
  authority in slice 2), `backend/http_api/mcp.py` (JSON-RPC transport), MCP credential handling in
  the auth owner (`backend/http_api/auth.py` or a cohesive helper next to it),
  `scripts/pacecraft_mcp_bridge.py` (desktop stdio bridge), a Settings section,
  tests, `docs/setup.md`, `README.md`, `docs/api-routes.md` (generated).
- Configuration: optional `MCP_ALLOWED_NETWORKS`, empty by default, so LAN
  access is opt-in and `/mcp` stays off; public ranges, catch-all ranges and
  trusted-proxy addresses are refused at startup.
- AGENTS.md: a named exception for MCP-origin local writes (slice 1).
- No new server runtime dependency, no schema change (credentials live in the
  existing key-value store, MCP turns in `coach_commands` rows).
