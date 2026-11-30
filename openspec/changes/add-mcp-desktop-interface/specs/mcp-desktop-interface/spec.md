# Spec Delta

## Purpose

Let the athlete coach with any MCP client (tested: Claude Desktop, Claude Code) through a private-network-only MCP endpoint that exposes the existing Coach tools under the existing server-side guards, authenticated by a dedicated, revocable credential.

## ADDED Requirements

### Requirement: MD1 Opt-in private-network MCP endpoint
The system SHALL serve MCP revision 2026-07-28 (stateless Streamable HTTP; legacy `initialize` clients too) at `POST /mcp`, one JSON-RPC request per POST with a JSON response and `Cache-Control: no-store`, only while a credential exists and `MCP_ALLOWED_NETWORKS` (empty by default) is set, and only to resolved client addresses in that list; otherwise it answers 404 or 403.

#### Scenario: Endpoint off by default
- **WHEN** no credential exists or `MCP_ALLOWED_NETWORKS` is empty
- **THEN** `/mcp` answers 404 and executes nothing

#### Scenario: Refused allowlist entries
- **WHEN** `MCP_ALLOWED_NETWORKS` holds an entry that is not loopback or private, is `0.0.0.0/0` or `::/0`, contains a `TRUSTED_PROXY_IPS` address, contains loopback while a trusted proxy is configured, or contains the container's readable default gateway
- **THEN** MCP stays off (404), the Settings card names the reason, and the app keeps running

#### Scenario: Address outside the list
- **WHEN** the resolved client address (direct peer, or the client behind one trusted proxy) is not in the list
- **THEN** the answer is HTTP 403 before the credential or body is read, logged as a warning with its reason only

#### Scenario: Request shape
- **WHEN** a request lacks `Content-Type: application/json`, lacks `Content-Length` or exceeds 256 KiB, is a JSON-RPC batch, uses `GET`, calls an unknown method, or carries an `Origin` header
- **THEN** it answers 415, 413, `-32600`, 405, 404 with `-32601` or 403 respectively, the size check runs before the body is read, and nothing is executed

Evidence:
- missing: added by slice 1 (`backend/http_api/mcp.py`, `backend/config.py:mcp_network_error`, `tests/test_mcp.py`)

### Requirement: MD11 MCP revision 2026-07-28 request rules
The system SHALL require on every 2026-07-28 request `params._meta` with the protocol version and client capabilities, matching `MCP-Protocol-Version`, `Mcp-Method` and, for `tools/call`, `prompts/get` and `resources/read`, `Mcp-Name` headers, and SHALL answer `server/discover` with its supported versions, capabilities and the Skills extension; it keeps no protocol session.

#### Scenario: Version and header errors
- **WHEN** a request names an unsupported version, omits the client capabilities, or sends a missing or different standard header
- **THEN** it answers HTTP 400 with `-32022` (with `data.supported`), `-32602` or `-32020`, and nothing is executed

#### Scenario: Discovery
- **WHEN** a client calls `server/discover`
- **THEN** the result lists `2026-07-28` first among `supportedVersions`, declares `tools`, `prompts`, `resources` and `io.modelcontextprotocol/skills`, carries `resultType`, `ttlMs`, `cacheScope` and `serverInfo`, and needs no earlier request

#### Scenario: Legacy client
- **WHEN** a client of revision 2025-11-25 or 2025-06-18 opens with `initialize` without the `_meta` version
- **THEN** it is served the legacy way with the same credential, network, scope and guard rules

Evidence:
- missing: added by slice 1 (`backend/http_api/mcp.py`, `tests/test_mcp.py`)

### Requirement: MD2 Dedicated MCP credential
The system SHALL authenticate `/mcp` only by a bearer credential created by a CSRF-checked session after APP_PASSWORD re-entry, shown once with `no-store`, stored only as an HMAC keyed by APP_PASSWORD, scoped `read` or `read_write`, limited to 5, expiring after 90 unused days and revocable; `/mcp` SHALL ignore session cookies and other routes SHALL reject the bearer.

#### Scenario: Creation and exposure
- **WHEN** the athlete creates a credential with the correct APP_PASSWORD
- **THEN** the response shows the token once with `Cache-Control: no-store`; the token is in no device snapshot, service-worker cache, state event, log, export or diagnostic, and an allowlist test keeps the credential records out of every settings read and export

#### Scenario: Failed authentication
- **WHEN** a request presents no token, a malformed token, an unknown id, a wrong secret or an expired credential
- **THEN** all take the same comparison path and answer the same HTTP 401 without executing anything, counted in a separate bucket of 10 per 900 seconds per client address before the body is read

#### Scenario: Session cookie on the MCP route
- **WHEN** a request to `/mcp` carries a valid session cookie but no valid bearer token
- **THEN** it is refused with HTTP 401; a session never authorizes MCP and a bearer token never authorizes another route

#### Scenario: Restore, password change and purge
- **WHEN** a restore validates the restored database, APP_PASSWORD changes, or the athlete confirms the local data purge
- **THEN** the restore deletes the credential records in the same transaction that deletes the restored sessions, a changed APP_PASSWORD leaves no stored digest valid and the next access deletes those records, and the purge deletes them

Evidence:
- missing: added by slice 1 (credential handling in the auth owner, `backend/backup/restore_validation.py`, tests)

### Requirement: MD3 MCP tools are allowlisted Coach tools
The system SHALL offer over MCP only Coach dialogue tools whose spec names an MCP scope, plus the static `get_coaching_playbook`, with the Coach's names and schemas except that the `_request` envelope omits `source_message_ids`, `remote_write` and `sync_scope`, which the server sets; `tools/call` SHALL run the Coach execution service, plan guard and dispatch.

#### Scenario: New or unknown tool
- **WHEN** a tool spec names no MCP scope, or a call names a tool not offered to the credential
- **THEN** the tool is not listed and its call fails with `tool_scope_denied` without effect

#### Scenario: One contract
- **WHEN** the MCP tool list is built
- **THEN** each offered schema equals its Coach dialogue schema apart from the three envelope fields

#### Scenario: Scope `read`
- **WHEN** a `read` credential lists tools
- **THEN** only local read tools are listed; no external food lookup, web search, provider job or write is offered

#### Scenario: External food tools
- **WHEN** a `read_write` credential calls `lookup_food` or `calculate_food_nutrition`
- **THEN** the call runs within a shared limit of 30 per hour, and `search_web_for_product_values` is never offered

#### Scenario: Athlete-named inputs
- **WHEN** a read tool derives an input from the athlete's own text in the Coach, such as named food sources or a named session id
- **THEN** over MCP that input is "nothing named" and is never taken from a model argument

Evidence:
- missing: added by slice 1 (read surface) and slice 2 (write surface)

### Requirement: MD4 Guard tiers over MCP
The system SHALL check every MCP write with the Coach write gate under an authority marked `mcp_origin` with `athlete_started` false, no remote request and no classifier, admitting only offered local writes without delete or bulk impact; deletes, archives, whole-plan, bulk and remote writes, provider pushes, approvals and illness overrides SHALL be denied.

#### Scenario: Ordinary local write
- **WHEN** a `read_write` credential calls an offered local write with valid scope, objects and period
- **THEN** it runs in the Coach's transaction with the plan guard and returns the Coach result with a receipt

#### Scenario: Removing or bulk call
- **WHEN** an offered tool's call archives, deletes or replaces records, or would exceed a turn or daily budget or a tool's own bulk threshold
- **THEN** it is denied with `impact_not_confirmed` or `cap_exceeded`, nothing is written, and the guidance names the Pacecraft app

#### Scenario: Guards keyed on an athlete-started turn
- **WHEN** a guard decides by `athlete_started` (connection check, full resync, illness override, approval)
- **THEN** an MCP call is denied by it

#### Scenario: Remote write and approvals
- **WHEN** the MCP tool list is built
- **THEN** Intervals.icu sync, Garmin push, sync-conflict resolution, adaptive replan preview and apply, undo preview, clarification and cancellation tools are absent, and no Coach proposal can be created, confirmed or consumed over MCP

#### Scenario: Body entry over MCP
- **WHEN** an MCP call saves or changes an entered weight, body fat or skinfold measurement
- **THEN** it is saved locally only, with no Garmin or Wahoo write

Evidence:
- missing: added by slice 2 (MCP authority, surface allowlist, tests)

### Requirement: MD5 One MCP turn, budgets, receipts and undo
The system SHALL group all MCP writes into one server-owned turn that opens with a write and closes after 30 minutes without one or when its whole-turn undo runs in the app, stored as a `coach_commands` row with 25 writes, 7 counted records, effect-key replay and change summary, plus a daily budget of 25 writes and 15 records.

#### Scenario: Receipt per write
- **WHEN** an MCP write commits
- **THEN** its result carries `receipt` with the MCP turn id, the change labels and `undoable`, and the change appears in the app's history with source `mcp`

#### Scenario: Budgets across credentials
- **WHEN** several credentials write, or writes continue after a turn closed
- **THEN** they share the one open turn and the daily budget, and a call over a budget is denied without effect

#### Scenario: Replay
- **WHEN** a call repeats an earlier successful effect of the turn
- **THEN** the stored result is returned with `replayed: true`

#### Scenario: Undo closes the turn
- **WHEN** the athlete runs the whole-turn undo of the open MCP turn in the app
- **THEN** the changes are restored and the next MCP write opens a new turn

#### Scenario: MCP text in the Coach context
- **WHEN** records last written by MCP enter the in-app Coach context
- **THEN** their free text is labelled "via MCP" with the credential's name and treated as untrusted data

Evidence:
- missing: added by slice 2

### Requirement: MD6 MCP logging, limits and untrusted text
The system SHALL log each MCP request with credential id, method, tool, outcome, reason, record count and duration but no arguments, results, headers or secrets, limit each credential to 120 requests per 60 seconds and provider refresh to 12 jobs per hour, gate `tools/call` by maintenance, and label provider text as data.

#### Scenario: Rate limit
- **WHEN** a limit is exceeded
- **THEN** the answer is HTTP 429 with `Retry-After` and nothing is executed

#### Scenario: Restore in progress
- **WHEN** `tools/call` arrives during a restore
- **THEN** it answers HTTP 503 `maintenance`

#### Scenario: Provider text with instructions
- **WHEN** a read result contains provider or calendar text that reads like an instruction
- **THEN** it is returned as labelled data and the server takes no action from it

Evidence:
- missing: added by slice 1

### Requirement: MD7 Client bridge
The repository SHALL provide a stdlib-only stdio bridge that takes the app's base URL as configuration, contacts only hosts resolving to loopback or private addresses, accepts plain HTTP only for IP literals and requires verified HTTPS for hostnames, reads the token from a file only its user can read, sends the standard MCP headers derived from each message, sends no cookies, follows no redirects and never prints the token or bodies.

#### Scenario: Public endpoint
- **WHEN** the configured host resolves to any address that is not loopback or private
- **THEN** the bridge refuses the connection with an error before sending anything

#### Scenario: Hostname over plain HTTP
- **WHEN** the base URL uses `http://` with a hostname instead of an IP literal
- **THEN** the bridge exits with an error before sending anything

#### Scenario: Readable token file
- **WHEN** the token file has group or other permission bits on POSIX
- **THEN** the bridge exits with an error naming the file permission, without reading the token

#### Scenario: Forwarding
- **WHEN** the client writes a JSON-RPC request to the bridge
- **THEN** the bridge returns the server's JSON response on stdout, and a notification without response writes nothing

Evidence:
- missing: added by slice 1 (`scripts/pacecraft_mcp_bridge.py`, its tests)

### Requirement: MD8 Phone coaching through an isolated Claude Code session
The setup documentation SHALL describe phone coaching through a Claude Code session reached by Remote Control, preferably in its own container (non-root, one `~/.claude` volume, no host mounts, egress restricted where feasible), otherwise under a separate OS user, with an allow-only Pacecraft tool list, a deny on the token path, a recommended `read` credential, and no cloud sessions.

#### Scenario: Container variant
- **WHEN** the athlete follows the preferred container setup
- **THEN** the docs and the example compose file run the session as a non-root, read-only container with one volume for `~/.claude` (login and token file) and no other host mount, a one-time interactive `/login`, a restart policy and the tool lockdown, mark the TTY and unattended Remote Control behaviour as unverified, and no CI job builds or publishes the image

#### Scenario: Locked-down session
- **WHEN** either phone setup is followed
- **THEN** the session loads only the `pacecraft` MCP server, its built-in tools are restricted to none with deny rules for shell, file, web and subagent tools and for the token path, and the docs state that deny rules are no security boundary

#### Scenario: Shared development machine
- **WHEN** the VM fallback runs on a machine that also hosts development work
- **THEN** the docs place the folder and the token file under a separate OS user, or, without one, warn that every process of that user can read the token

#### Scenario: Machine offline
- **WHEN** the machine is off or asleep, loses the network or the session ends
- **THEN** the docs state that phone coaching stops until the session is restarted, and that a cloud session is no substitute

Evidence:
- missing: added by slice 1 (`docs/setup.md`, `docs/examples/coach-container/`)

### Requirement: MD9 Coaching knowledge from the Coach's own source
The system SHALL expose the Coach's static coaching knowledge over MCP as prompts and through the read tool `get_coaching_playbook`, produced by the Coach's own prompt and playbook functions plus one fixed MCP note, containing no athlete data, so an analysis, plan or nutrition answer over MCP follows the same playbook as in the app.

#### Scenario: Same text as the Coach
- **WHEN** `prompts/get` or `get_coaching_playbook` is called for a request kind and sport
- **THEN** the text equals the Coach's `playbook_for` output (or `nutrition_playbook`, or the core prompt) followed by the fixed MCP note, and no copy of the playbook exists for MCP

#### Scenario: Skills extension
- **WHEN** a client calls `skills/list`, `skills/get` or `resources/read` for a `skill://` URI
- **THEN** it gets the skills `session-analysis`, `week-planning`, `meal-logging` and `morning-checkin`, each a SKILL.md with `name` and `description` frontmatter plus `coach-rules.md`, every file listed with its `sha256:` digest and byte size and built from the Coach's own texts; an unknown URI answers `-32602`, and no skill changes a guard

#### Scenario: No athlete data
- **WHEN** the coaching texts are built for a seeded athlete
- **THEN** they are built without database access and contain no value from the athlete's records

Evidence:
- missing: added by slice 1 (`backend/coach/playbooks.py` callers, tests)

### Requirement: MD10 Planning, session analysis and nutrition over MCP
The system SHALL let an MCP client analyse sessions, read nutrition and read planning in slice 1, and log and edit meals and create and edit single future plan units in slice 2, through the Coach's tools and guards; week plans, whole-plan changes and deletes SHALL wait for the in-app confirmation stage.

#### Scenario: Session analysis
- **WHEN** a `read` credential analyses a completed session
- **THEN** `get_activity_details` returns the same laps, per-lap derivations, session report checks, comparable sessions, weather and planned units as for the in-app analysis, `read_coach_context` returns the thresholds in effect and recovery, and the `session_analysis` playbook for that sport is available

#### Scenario: Nutrition read
- **WHEN** a `read` credential reads nutrition
- **THEN** it gets the diary, saved products and templates, targets and the energy card, and no external food lookup is offered

#### Scenario: Meal logging
- **WHEN** a `read_write` credential logs or edits a meal within the budgets
- **THEN** it may look up foods within 30 calls per hour, the entry is saved with its receipt, and a delete of an entry, template or product is denied

#### Scenario: Planning read
- **WHEN** a `read` credential reads planning
- **THEN** it gets the planned units, the library, the training plans, the competitions, the profile and the planning brief

#### Scenario: Single future unit
- **WHEN** a `read_write` credential creates or edits one future unit within the budgets
- **THEN** the plan guard checks it and it is saved with its receipt

#### Scenario: Week plan
- **WHEN** an MCP client tries to write a week plan beyond 7 counted records or to commit or replace a whole plan
- **THEN** it is denied without effect, and the guidance names the app until the confirmation stage exists

Evidence:
- missing: added by slice 1 (reads, playbooks) and slice 2 (writes)
