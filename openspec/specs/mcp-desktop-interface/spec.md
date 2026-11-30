# mcp-desktop-interface Specification

## Purpose

Let the athlete coach with any MCP client (tested: Claude Desktop, Claude Code) through a private-network-only MCP endpoint that exposes the existing Coach tools under the existing server-side guards, authenticated by a dedicated, revocable credential.

## Requirements

### Requirement: MD1 Opt-in private-network MCP endpoint
The system SHALL serve MCP revision 2026-07-28 (stateless Streamable HTTP; legacy `initialize` clients too) at `POST /mcp`, one JSON-RPC request per POST with a JSON response and `Cache-Control: no-store`, only while a credential exists and `MCP_ALLOWED_NETWORKS` (empty by default) is set, and only to resolved client addresses in that list; otherwise it answers 404 or 403.

#### Scenario: Endpoint off by default
- **WHEN** no credential exists or `MCP_ALLOWED_NETWORKS` is empty
- **THEN** `/mcp` answers 404 and executes nothing

#### Scenario: Refused allowlist entries
- **WHEN** `MCP_ALLOWED_NETWORKS` holds an entry outside a single allowed block (loopback, RFC 1918, link-local, `100.64.0.0/10`, IPv6 unique-local or link-local; never Teredo, 6to4 or NAT64), contains a `TRUSTED_PROXY_IPS` address, contains loopback while a trusted proxy is configured, or contains the container's readable default gateway
- **THEN** MCP stays off (404), the Settings card names the reason, and the app keeps running

#### Scenario: Address outside the list
- **WHEN** the socket peer's address is not in the list (`X-Forwarded-For` is never read; a peer in `TRUSTED_PROXY_IPS` answers 404 instead)
- **THEN** the answer is HTTP 403 before the credential or body is read, logged as a warning with its reason only

#### Scenario: Request shape
- **WHEN** a request lacks `Content-Type: application/json`, lacks `Content-Length` or exceeds 256 KiB, is a JSON-RPC batch, uses `GET`, calls an unknown method, or carries an `Origin` header
- **THEN** it answers 415, 413, `-32600`, 405, 404 with `-32601` or 403 respectively, the size check runs before the body is read, and nothing is executed

Evidence:
- `backend/config.py:mcp_network_error`
- `backend/http_api/mcp.py:McpRoutes._admit`
- `backend/http_api/mcp.py:McpRoutes._post`
- `tests/test_mcp.py:EndpointTests.test_network_origin_bearer_and_shape_checks`
- `tests/test_mcp.py:EndpointTests.test_off_until_networks_and_a_credential_exist`
- `tests/test_mcp.py:NetworkConfigTests`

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
- `backend/http_api/mcp.py:McpRoutes._dispatch`
- `backend/http_api/mcp.py:McpRoutes._modern`
- `tests/test_mcp.py:EndpointTests.test_initialize_lists_and_calls_read_tools`
- `tests/test_mcp.py:EndpointTests.test_revision_2026_07_28_discover_and_header_rules`

### Requirement: MD2 Dedicated MCP credential
The system SHALL authenticate `/mcp` only by a bearer credential created by a CSRF-checked session after APP_PASSWORD re-entry, shown once with `no-store`, stored only as an HMAC keyed by APP_PASSWORD, scoped `read` or `read_write`, limited to 5, expiring after 90 unused days and revocable; `/mcp` SHALL ignore session cookies and other routes SHALL reject the bearer.

#### Scenario: Creation and exposure
- **WHEN** the athlete creates a credential with the correct APP_PASSWORD
- **THEN** the response shows the token once with `Cache-Control: no-store`; the token is in no device snapshot, service-worker cache, state event, log, export or diagnostic, and the credential key is in the credential key set that a test keeps out of every export, diagnostic and privacy-state read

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
- `backend/backup/restore_validation.py:DatabaseRestoreValidationService.validate`
- `backend/http_api/mcp.py:McpRoutes._create`
- `backend/coach/mcp_credentials.py:McpCredentialStore`
- `backend/provider_credentials.py:CREDENTIAL_KV_KEYS`
- `public/provider-connections.js:createMcpCredential`
- `tests/test_mcp.py:CredentialStoreTests`
- `tests/test_mcp.py:EndpointTests.test_failed_bearer_checks_are_limited_per_address`
- `tests/test_mcp.py:EndpointTests.test_settings_routes_create_list_and_revoke`
- `tests/test_mcp.py:RestoreTests`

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

#### Scenario: Athlete-named inputs
- **WHEN** a read tool derives an input from the athlete's own text in the Coach, such as named food sources or a named session id
- **THEN** over MCP that input is "nothing named" and is never taken from a model argument

Evidence:
- `backend/coach/mcp_surface.py:McpCoachSurface`
- `backend/coach/tool_specs.py:MCP_SCOPES`
- `tests/test_mcp.py:SurfaceTests`

### Requirement: MD6 MCP logging, limits and untrusted text
The system SHALL log each MCP request with credential id, method, tool, outcome, reason, record count and duration but no arguments, results, headers or secrets, limit each credential to 120 requests per 60 seconds, gate every MCP request by maintenance, and label provider text as data.

#### Scenario: Rate limit
- **WHEN** a limit is exceeded
- **THEN** the answer is HTTP 429 with `Retry-After` and nothing is executed

#### Scenario: Restore in progress
- **WHEN** an MCP request arrives during a restore
- **THEN** it answers HTTP 503 `maintenance`

#### Scenario: Provider text with instructions
- **WHEN** a read result contains provider or calendar text that reads like an instruction
- **THEN** it is returned as labelled data and the server takes no action from it

Evidence:
- `backend/http_api/mcp.py:McpRoutes._credential`
- `backend/http_api/mcp.py:McpRoutes._log`
- `tests/test_mcp.py:EndpointTests.test_maintenance_refuses_mcp_during_a_restore`
- `tests/test_mcp.py:EndpointTests.test_network_origin_bearer_and_shape_checks`

### Requirement: MD7 Client bridge
The repository SHALL provide a stdlib-only stdio bridge that takes the app's base URL as configuration, contacts only hosts in the allowed blocks of MD1, accepts plain HTTP only for IP literals, reads its token from `~/.pacecraft/mcp-token` or `PACECRAFT_MCP_TOKEN_FILE` in the home directory, owned and readable by its user only, sends the standard MCP headers, no cookies and no redirects, and never prints the token or bodies.

#### Scenario: Public endpoint
- **WHEN** the configured host resolves to any address outside the allowed blocks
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
- `scripts/pacecraft_mcp_bridge.py`
- `tests/test_pacecraft_mcp_bridge.py`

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
- `docs/examples/coach-container/compose.yaml`
- `docs/setup.md`
- `tests/test_mcp.py:ExampleTests`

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
- `backend/coach/mcp_surface.py:coaching_text`
- `backend/coach/mcp_surface.py:skills`
- `tests/test_mcp.py:EndpointTests.test_skills_are_served_with_digests_and_read_as_resources`
- `tests/test_mcp.py:SurfaceTests.test_playbooks_are_the_coach_texts_without_athlete_data`
- `tests/test_mcp.py:SurfaceTests.test_skills_are_built_from_the_coach_texts`

### Requirement: MD10 Planning, session analysis and nutrition over MCP
The system SHALL let an MCP client analyse sessions, read nutrition and read planning through the Coach's own read tools and playbooks; no MCP credential can write, look up foods externally or start a provider job.

#### Scenario: Session analysis
- **WHEN** a `read` credential analyses a completed session
- **THEN** `get_activity_details` returns the same laps, per-lap derivations, session report checks, comparable sessions, weather and planned units as for the in-app analysis, `read_coach_context` returns the thresholds in effect and recovery, and the `session_analysis` playbook for that sport is available

#### Scenario: Nutrition read
- **WHEN** a `read` credential reads nutrition
- **THEN** it gets the diary, saved products and templates, targets and the energy card, and no external food lookup is offered

#### Scenario: Planning read
- **WHEN** a `read` credential reads planning
- **THEN** it gets the planned units, the library, the training plans, the competitions, the profile and the planning brief

Evidence:
- `backend/coach/mcp_surface.py:McpCoachSurface.call`
- `backend/coach/tool_specs.py:MCP_SCOPES`
- `tests/test_mcp.py:SurfaceTests.test_read_scope_lists_the_coach_schemas_plus_the_playbook_tool`
