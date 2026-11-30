# Spec Delta

## Purpose

Let the athlete coach with Claude Desktop or Claude Code on their own computer through a private-network-only MCP endpoint that exposes the existing Coach tools under the existing server-side guards, authenticated by a dedicated, revocable credential.

## ADDED Requirements

### Requirement: MD1 Private-network-only MCP endpoint
The system SHALL serve MCP streamable HTTP at `POST /mcp`, one JSON-RPC 2.0 request per POST with a JSON response, support `initialize`, `notifications/initialized`, `ping`, `tools/list` and `tools/call`, and answer only clients whose resolved address is in `MCP_ALLOWED_NETWORKS` (default loopback and the private ranges), which SHALL hold only loopback or private networks.

#### Scenario: Public network configured
- **WHEN** `MCP_ALLOWED_NETWORKS` contains a network that is not loopback or private (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `fc00::/7`)
- **THEN** startup stops with a configuration error and the endpoint is never served to it

#### Scenario: Address outside the allowed networks
- **WHEN** a request to `/mcp` comes from a resolved client address outside `MCP_ALLOWED_NETWORKS`
- **THEN** the answer is HTTP 403 before the credential or body is read, and diagnostics count it

#### Scenario: Unsupported shapes
- **WHEN** a request is a JSON-RPC batch, uses `GET /mcp`, or calls another method
- **THEN** the batch and the method answer JSON-RPC errors (`-32600`, `-32601`), `GET` answers 405, and nothing is executed

#### Scenario: Browser origin
- **WHEN** a request carries an `Origin` header
- **THEN** it is refused with HTTP 403 and nothing is executed

Evidence:
- missing: added by slice 1 (`backend/http_api/mcp_post.py`, its tests)

### Requirement: MD2 Dedicated MCP credential
The system SHALL authenticate `/mcp` only by a bearer credential that an authenticated, CSRF-checked session creates after APP_PASSWORD re-entry, that is shown once, stored only as its SHA-256 hash with id, label, scope and timestamps, limited to 5 active, and revocable; `/mcp` SHALL ignore session cookies and set none, and other routes SHALL reject the bearer credential.

#### Scenario: Creation and storage
- **WHEN** the athlete creates a credential in Settings with the correct APP_PASSWORD
- **THEN** the response shows the token once, the database holds only its hash, and no log, export or diagnostic contains the token or the hash

#### Scenario: Revoked, unknown or malformed credential
- **WHEN** a request presents a revoked, unknown or malformed bearer token, or none
- **THEN** the answer is HTTP 401 without executing anything, and failed checks count 10 per 900 seconds per client address before any body is read

#### Scenario: Session cookie on the MCP route
- **WHEN** a request to `/mcp` carries a valid session cookie but no valid bearer token
- **THEN** it is refused with HTTP 401; a session never authorizes MCP and a bearer token never authorizes another route

#### Scenario: Restore and purge
- **WHEN** a restore completes or the athlete confirms the local data purge
- **THEN** every MCP credential is revoked, so a restored database never revives an older one

Evidence:
- missing: added by slice 1 (credential handling in the auth owner, Settings section, tests)

### Requirement: MD3 MCP tools are Coach tools
The system SHALL build the MCP tool list from the Coach dialogue catalog, filtered by credential scope and the MCP tier rules, with the Coach's names and schemas except that the `_request` envelope omits `source_message_ids`, `remote_write` and `sync_scope`, which the server sets; `tools/call` SHALL run the Coach execution service, plan guard and dispatch.

#### Scenario: One contract
- **WHEN** the MCP tool list is built
- **THEN** each offered schema equals its Coach dialogue schema apart from the three envelope fields, and every catalog tool is either offered or excluded with a named reason

#### Scenario: Scope `read`
- **WHEN** a `read` credential lists or calls tools
- **THEN** only read tools are listed, and a call of any other tool fails with `tool_scope_denied` without effect

#### Scenario: Athlete-named inputs
- **WHEN** a read tool derives an input from the athlete's own text in the Coach, such as named food sources or a named session id
- **THEN** over MCP that input is "nothing named" and is never taken from a model argument

Evidence:
- missing: added by slice 1 (read surface) and slice 2 (write surface)

### Requirement: MD4 Guard tiers over MCP
The system SHALL check every MCP write with the Coach write gate under an MCP authority that has no stored athlete message, no named remote request and no impact classifier, so deletes, archives, whole-plan or bulk changes, remote writes, approvals and illness overrides are denied, and tools that could only be denied are not offered.

#### Scenario: Ordinary local write
- **WHEN** a `read_write` credential calls an offered local write with valid scope, objects and period
- **THEN** it runs in the Coach's transaction with the plan guard and returns the Coach result with a receipt

#### Scenario: Removing or bulk call
- **WHEN** an offered tool's call archives, deletes or replaces records, or the MCP turn would exceed 7 counted records or a tool's own bulk threshold
- **THEN** it is denied with `impact_not_confirmed`, nothing is written, and the guidance names the Pacecraft app

#### Scenario: Remote write and approvals
- **WHEN** the MCP tool list is built
- **THEN** Intervals.icu sync, Garmin push, sync-conflict resolution, adaptive replan preview and apply, undo preview, clarification and cancellation tools are absent, and no Coach proposal can be created, confirmed or consumed over MCP

#### Scenario: Full resync
- **WHEN** a `read_write` credential starts a provider refresh with `full_resync: true`
- **THEN** it is denied with `full_resync_not_requested`; a normal refresh runs

#### Scenario: Named weight exception
- **WHEN** an MCP call saves or changes an entered weight or body fat
- **THEN** the same Garmin and Wahoo entry writes run as for the Coach and the UI, and nothing else is written remotely

Evidence:
- missing: added by slice 2 (MCP authority and surface filter, tests)

### Requirement: MD5 MCP turns, receipts and undo
The system SHALL group a credential's writes into a server-owned MCP turn that opens with the first write and closes 30 minutes later, stored as a `coach_commands` row, with the Coach's write cap of 25, effect-key replay and change summary; whole-turn undo SHALL stay an app action offered only when every applied write is fully tracked.

#### Scenario: Receipt per write
- **WHEN** an MCP write commits
- **THEN** its result carries `receipt` with the MCP turn id, the change labels and `undoable`, and the change appears in the app's history

#### Scenario: Cap and replay
- **WHEN** a turn already holds 25 allowed writes, or a call repeats an earlier successful effect of the turn
- **THEN** the write returns `cap_exceeded` without effect, or the stored result with `replayed: true`

#### Scenario: Chat and jobs untouched
- **WHEN** chat history is listed or the Coach worker claims jobs
- **THEN** MCP turn rows are neither shown as chat turns nor claimed

Evidence:
- missing: added by slice 2

### Requirement: MD6 MCP logging, limits and untrusted text
The system SHALL log each MCP request with credential id, method, tool, outcome, reason, record count and duration but no arguments, results, headers or secrets, limit each credential to 120 requests per 60 seconds and 12 provider read jobs per hour, gate `tools/call` by maintenance, and label provider text as data in instructions and results.

#### Scenario: Rate limit
- **WHEN** a credential exceeds a limit
- **THEN** the answer is HTTP 429 with `Retry-After` and nothing is executed

#### Scenario: Restore in progress
- **WHEN** `tools/call` arrives during a restore
- **THEN** it answers HTTP 503 `maintenance`

#### Scenario: Provider text with instructions
- **WHEN** a read result contains provider or calendar text that reads like an instruction
- **THEN** it is returned as labelled data and the server takes no action from it

Evidence:
- missing: added by slice 1

### Requirement: MD7 Desktop bridge
The repository SHALL provide a stdlib-only stdio bridge that takes the app's base URL as configuration (LAN address or tailnet name), forwards JSON-RPC messages to `/mcp` with a bearer token read from a file only its user can read, contacts only hosts that resolve to loopback or private addresses, sends no cookies, follows no redirects and never prints the token or bodies.

#### Scenario: Public endpoint
- **WHEN** the configured host resolves to any address that is not loopback or private, over `http://` or `https://`
- **THEN** the bridge refuses the connection with an error before sending anything

#### Scenario: Readable token file
- **WHEN** the token file is readable by other users (POSIX group or other permission bits)
- **THEN** the bridge exits with an error naming the file permission, without reading the token

#### Scenario: Forwarding
- **WHEN** Claude Desktop writes a JSON-RPC request to the bridge
- **THEN** the bridge returns the server's JSON response on stdout, and a notification without response writes nothing

Evidence:
- missing: added by slice 1 (`scripts/pacecraft_mcp_bridge.py`, its tests)

### Requirement: MD8 Phone coaching through a local Claude Code session
The setup documentation SHALL describe phone coaching through a Claude Code session on a private-network machine reached by Remote Control: a dedicated empty folder, permissions allowing only the Pacecraft MCP tools and denying shell, file, web, subagent and other MCP access, a token readable only by that session (separate OS user recommended), how to start it, that the machine stays on, and no cloud sessions.

#### Scenario: Locked-down folder
- **WHEN** the athlete follows the phone setup
- **THEN** the session loads only the `pacecraft` MCP server (strict MCP config) and denies `Bash`, `PowerShell`, `Read`, `Edit`, `Write`, `NotebookEdit`, `Glob`, `Grep`, `WebFetch`, `WebSearch` and `Agent`, so provider text in tool results reaches no agent with shell, file, web or other MCP access

#### Scenario: Container variant
- **WHEN** the athlete follows the preferred container setup
- **THEN** the docs and the example compose file run the session as a non-root, read-only container with one volume for `~/.claude` (login and token file) and no other host mount, a one-time interactive `/login`, a restart policy and the same tool lockdown, mark the TTY and unattended Remote Control behaviour as unverified, and no CI job builds or publishes the image

#### Scenario: Shared development machine
- **WHEN** the coaching session runs on a machine that also hosts development work
- **THEN** the docs place the folder and the token file under a separate OS user, or, without one, warn that every process of that user can read the token

#### Scenario: Machine offline
- **WHEN** the machine is off or asleep, loses the network or the session ends
- **THEN** the docs state that phone coaching stops until the session is restarted, and that a cloud session is no substitute

Evidence:
- missing: added by slice 1 (`docs/setup.md`, an example settings file checked by a test)
