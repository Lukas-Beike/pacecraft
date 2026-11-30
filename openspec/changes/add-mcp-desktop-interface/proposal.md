# Proposal

## Why

The athlete wants to coach with Claude Desktop (and Claude Code) on their Claude
subscription instead of paying API usage for the in-app Coach (#4389). Claude
Desktop reaches local tools through the Model Context Protocol (MCP). Pacecraft
stays on the trusted LAN / private VPN: a claude.ai or phone-app connector would
need public reachability and was not chosen (athlete decision 1, 2026-11-30).
The design does not depend on Tailscale: clients reach the app by its LAN
address or its tailnet name, whichever the athlete uses, never a public one.

## What Changes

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
  shown once, stored only as a SHA-256 hash in the encrypted database, scoped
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
  and undo previews stay in the Pacecraft app. Tools that could only ever be
  denied are not offered.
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

None. The Coach tool authority, session and CSRF requirements stay as they are;
the new capability states how MCP sits beside them without changing them.

## Impact

- New: `backend/coach/mcp_surface.py` (tool surface and MCP authority, slice 1/2),
  `backend/http_api/mcp_post.py` (JSON-RPC transport), MCP credential handling in
  the auth owner (`backend/http_api/auth.py` or a cohesive helper next to it),
  `scripts/pacecraft_mcp_bridge.py` (desktop stdio bridge), a Settings section,
  tests, `docs/setup.md`, `README.md`, `docs/api-routes.md` (generated).
- Configuration: optional `MCP_ALLOWED_NETWORKS` (default: loopback and the
  private ranges `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`,
  `100.64.0.0/10`, `fc00::/7`; public ranges are refused even if configured).
- No new server runtime dependency, no schema change (credentials live in the
  existing key-value store, MCP turns in `coach_commands` rows).
