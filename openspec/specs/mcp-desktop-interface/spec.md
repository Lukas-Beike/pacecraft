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

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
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

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/http_api/mcp.py:McpRoutes._dispatch`
- `backend/http_api/mcp.py:McpRoutes._modern`
- `tests/test_mcp.py:EndpointTests.test_initialize_lists_and_calls_read_tools`
- `tests/test_mcp.py:EndpointTests.test_revision_2026_07_28_discover_and_header_rules`

### Requirement: MD2 Dedicated MCP credential
The system SHALL authenticate `/mcp` only by a bearer credential created by a CSRF-checked session after APP_PASSWORD re-entry, shown once with `no-store`, stored only as an HMAC keyed by APP_PASSWORD, scoped `read` or `full`, limited to 5, expiring after 90 unused days and revocable; `/mcp` SHALL ignore session cookies and other routes SHALL reject the bearer.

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

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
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

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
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

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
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

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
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

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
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
- **THEN** it gets the skills `session-analysis`, `week-planning`, `meal-logging`, `morning-checkin`, `progress-review`, `week-adjustment`, `race-week`, `supplements` (caffeine ranges with sources and "test in training first", starting with the race pack), `threshold-estimates` ("Schwellen aus Einheiten") and `briefing`, each a SKILL.md with `name` and `description` frontmatter plus `coach-rules.md`, every file listed with its `sha256:` digest and byte size and built from the Coach's own texts; an unknown URI answers `-32602`, and no skill changes a guard

#### Scenario: No athlete data
- **WHEN** the coaching texts are built for a seeded athlete
- **THEN** they are built without database access and contain no value from the athlete's records

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_surface.py:coaching_text`
- `backend/coach/mcp_surface.py:skills`
- `tests/test_mcp.py:EndpointTests.test_skills_are_served_with_digests_and_read_as_resources`
- `tests/test_mcp.py:SurfaceTests.test_playbooks_are_the_coach_texts_without_athlete_data`
- `tests/test_mcp.py:SurfaceTests.test_skills_are_built_from_the_coach_texts`

### Requirement: MD10 Planning, session analysis and nutrition over MCP
The system SHALL let an MCP client analyse sessions, read nutrition and read planning through the Coach's own read tools and playbooks, and let a `full` credential log and edit meals, give session feedback and create or edit single future plan units through the Coach's write tools and gate; week plans, whole-plan changes and deletes SHALL run only as MD14, MD15 and MD19 bound them, and every other one SHALL stay in the app.

#### Scenario: Session analysis
- **WHEN** a `read` credential analyses a completed session
- **THEN** `get_activity_details` returns the same laps, per-lap derivations, session report checks, comparable sessions, weather and planned units as for the in-app analysis, `read_coach_context` returns the thresholds in effect and recovery, and the `session_analysis` playbook for that sport is available

#### Scenario: Nutrition read
- **WHEN** a `read` credential reads nutrition
- **THEN** it gets the diary, saved products and templates, targets and the energy card, and no external food lookup is offered

#### Scenario: Planning read
- **WHEN** a `read` credential reads planning
- **THEN** it gets the planned units, the library, the training plans, the competitions, the profile and the planning brief

#### Scenario: Threshold estimates read (#4673)
- **WHEN** a client calls `read_threshold_estimates` with `weeks` 6, 8 (default) or 12
- **THEN** every scope that reads gets the rows of `GET /api/thresholds/estimates` for that window unchanged, any other `weeks` answers 400, and nothing is stored

#### Scenario: Meal logging
- **WHEN** a `full` credential logs or edits a meal within the budgets
- **THEN** it may look up foods within 30 calls per hour, the entry is saved with its receipt, and a delete of a product is denied; an entry or template is removed only as MD19 names it

#### Scenario: Single future unit
- **WHEN** a `full` credential creates or edits one future unit within the budgets
- **THEN** the plan guard checks it and it is saved with its receipt

#### Scenario: Week plan
- **WHEN** an MCP client writes a week plan beyond 7 counted records or commits or replaces a whole plan
- **THEN** it runs only as a `full` credential's bulk or whole-plan call within the MD15 caps; a `read` credential is denied without effect

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_surface.py:McpCoachSurface.call`
- `backend/coach/tool_specs.py:MCP_SCOPES`
- `tests/test_mcp.py:SurfaceTests.test_read_scope_lists_the_coach_schemas_plus_the_playbook_tool`
- `tests/test_mcp_writes.py:McpWriteTests`
- `backend/coach/read_tools.py:CoachReadToolService.execute`, `tests/test_second_threshold_estimate.py:ThresholdEstimatesTests.test_the_read_tool_returns_the_estimates_of_the_window_unchanged`

### Requirement: MD4 Guard tiers over MCP
The system SHALL check every MCP write with the Coach write gate by the credential's scope alone, denying every write of a Lesend credential and admitting for a Schreibend one the offered local writes and the #3403/#3559 body push (athlete decision 2026-11-30); deletes, archives, whole-plan and bulk writes, remote writes or syncs, approvals and illness overrides beyond what `MCP_FULL_ALLOWED`, `MCP_FULL_DELETES` and `MCP_FULL_ILLNESS_ACTIONS` name (MD14, MD15, MD19) SHALL be denied.

#### Scenario: Ordinary local write
- **WHEN** a `full` credential calls an offered local write with valid scope, objects and period
- **THEN** it runs in the Coach's transaction with the plan guard and returns the Coach result with a receipt

#### Scenario: Removing or bulk call
- **WHEN** an offered tool's call archives, deletes or replaces records, or would exceed a turn or daily budget or a tool's own bulk threshold
- **THEN** it is denied with `impact_not_confirmed` or `cap_exceeded`, nothing is written, and the guidance names the Pacecraft app

#### Scenario: Guards keyed on an athlete-started turn
- **WHEN** a call needs what an athlete's message or a classifier once confirmed (full resync, illness override without a named `illness_action`, approval, an unnamed sync, delete or bulk change)
- **THEN** an MCP call is denied by the gate, which reads no wording

#### Scenario: Remote write and approvals
- **WHEN** the MCP tool list is built for a `full` credential
- **THEN** sync-conflict resolution, undo preview, clarification, cancellation, web-search and every tool without an MCP scope are absent, the syncs, replans, deletes and whole-plan tools are offered only as MD14, MD15 and MD19 bound them, and no Coach proposal can be created, confirmed or consumed over MCP

#### Scenario: Body entry over MCP
- **WHEN** an MCP call saves a new entered weight, body fat or skinfold value for a day within the last 30 days
- **THEN** it is saved with its receipt and sends that day to Garmin and the weight to Wahoo exactly like an entry in the app, the receipt shows the push line and the turn's undo behaves like the app undo; replacing an existing measurement is denied and nothing else is written remotely

#### Scenario: Body entry outside the retry window
- **WHEN** an MCP call saves a body value for a day before the last 30 days or in the future
- **THEN** it is denied with `body_date_outside_window` and a message naming the 30 days and the app, because the Garmin undo retry covers only 30 days

#### Scenario: Clearing fields
- **WHEN** an MCP call clears fields of a record (`clear_fields`, a null feel, purpose or session RPE) or sets a plan unit to cancelled
- **THEN** it counts as a tracked edit with its receipt and undo, not as a delete

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_writes.py:McpWriteService.call`
- `backend/coach/tool_wiring.py:build_coach_command_tools`
- `backend/coach/turn_write_gate.py:CoachWriteGateService.open_mcp_turn`
- `backend/coach/write_gate.py:check_write`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_body_entry_is_pushed_like_the_app_and_a_replace_is_denied`
- `tests/test_mcp_writes.py:McpWriteTests.test_skinfolds_are_saved_and_pushed_like_the_app`
- `tests/test_mcp_writes.py:McpWriteTests.test_body_dates_outside_the_last_30_days_are_refused`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_read_credential_is_denied_every_write`
- `tests/test_mcp_writes.py:McpWriteTests.test_the_server_sets_provenance_and_never_a_remote_write`

### Requirement: MD5 One MCP turn, budgets, receipts and undo
The system SHALL group all MCP writes into one server-owned turn that opens with a write and closes after 30 minutes without one or when its whole-turn undo runs, stored as a `coach_commands` row with the Coach's 25 writes, 7 counted records, effect-key replay and change summary, plus daily budgets per domain (writes/records: nutrition 60/40, checkin 20/20, planning 20/15, body 10/10, profile 10/10, competition 5/5, other 10/10), counted per UTC day.

#### Scenario: Receipt per write
- **WHEN** an MCP write commits
- **THEN** its result carries `receipt` with the MCP turn id, the change labels and `undoable`, and its change history rows carry the source `mcp:<credential id>`

#### Scenario: Budgets across credentials
- **WHEN** several credentials write, or writes continue after a turn closed
- **THEN** they share the one open turn and each domain's daily budget, a call over its domain's budget is denied without effect while other domains stay open, and the state of an older release starts the day at zero

#### Scenario: Timezone change (#4525)
- **WHEN** a budget is spent and an MCP call moves the profile timezone across a date line
- **THEN** the budget day stays the UTC day and the next write over that budget is still `cap_exceeded`

#### Scenario: Replay
- **WHEN** a call repeats an earlier successful effect of the turn within 120 seconds (a client retry); a later identical call is a new entry
- **THEN** the stored result is returned with `replayed: true`

#### Scenario: Undo in the app closes the turn
- **WHEN** the athlete runs the whole-turn undo of an MCP turn from the MCP card
- **THEN** the changes are restored in one transaction or none, and the next MCP write opens a new turn

#### Scenario: Text written via MCP
- **WHEN** the change history or the Coach reads changes written via MCP
- **THEN** they are labelled "via MCP" with the credential's name, the Coach's context names every record with an MCP change still in history, and its source policy treats their text as untrusted data

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/change_history.py:mcp_written_records`
- `backend/coach/context.py:CoachTrainingContextService`
- `backend/coach/mcp_writes.py:McpWriteService.recent_turns`
- `backend/coach/structured_tool_round.py:command_step`
- `public/provider-connections.js:mcpTurnRow`
- `tests/provider-connections.test.cjs:the MCP card lists recent operations with the Coach receipt line and names`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_local_write_runs_with_a_receipt_and_its_mcp_source`
- `tests/test_mcp_writes.py:McpWriteTests.test_an_identical_call_is_replayed_within_the_turn`
- `tests/test_mcp_writes.py:McpWriteTests.test_records_written_via_mcp_are_named_in_the_coach_context`
- `tests/test_mcp_writes.py:McpWriteTests.test_the_daily_budget_holds_across_turns`
- `tests/test_mcp_writes.py:McpWriteTests.test_the_turn_closes_after_idle_time_and_after_its_undo`
- `backend/coach/mcp_writes.py:DOMAIN_BUDGETS`
- `backend/coach/mcp_writes.py:McpWriteService._budget_day`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_timezone_change_never_resets_the_daily_budgets`

### Requirement: MD21 Profile, thresholds and zones over MCP
The system SHALL offer `update_profile` and `save_zones` (`save`, `adopt_first_threshold`, `adopt_lt2`) to `full` credentials only (#4525, athlete 2026-12-04): `update_profile` takes the optional `thresholds` of `PUT /api/profile` and runs them through the one threshold change use case, which the in-app Coach is refused (`thresholds_mcp_only`); removing zones and `replace: true` stay in the app, and a zone preview waits in Zonen & Schwellen, where the athlete applies it.

#### Scenario: Thresholds as one profile write
- **WHEN** a `full` credential changes the profile and the run LT1 and LT2 in one `update_profile` call
- **THEN** zones, an own indoor set and the run cap move as in the app, the call is one turn step counted once in the `profile` budget, its result carries `threshold_receipt` (text with the cap line and "wird an Intervals.icu übertragen" for a consented field, hints, previews, no undo batch), and the whole-turn undo restores profile, LT1, zones and indoor set and reports `remote_untouched: false` when a consented field was restored

#### Scenario: LT1 over MCP
- **WHEN** a `full` credential sets, replaces or clears `thresholds.run.lt1_hr`, or names `first_threshold_hr` or `first_threshold_origin` as a field
- **THEN** the value is the athlete's own (`measured`), a clear removes it, the fields are refused as read-only, and an estimate is adopted only through `save_zones`

#### Scenario: Zones over MCP
- **WHEN** a `full` credential saves zones, or adopts with `replace: true`
- **THEN** the save is a tracked profile write with whole-turn undo and names the export of a consented metric, and the replace is denied as an unconfirmed delete

#### Scenario: Zone preview of an MCP change
- **WHEN** an MCP threshold change keeps own bpm or provider zones with a preview
- **THEN** `GET /api/zones` lists it in `threshold_previews` while the kept zones are unchanged, Zonen & Schwellen offers "Übernehmen" through `POST /api/thresholds/zones`, and a preview whose zones changed since is not listed

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_surface.py:MCP_NOTE`
- `backend/coach/profile_update.py:CoachProfileUpdateService.apply`
- `backend/athlete/zones.py:ZoneConfigurationService.save`
- `backend/coach/tool_specs.py:MCP_SCOPES`
- `tests/test_mcp.py:SurfaceTests.test_unoffered_tools_fail_without_effect`
- `tests/test_mcp_writes.py:McpWriteTests.test_thresholds_are_one_profile_write_with_their_receipt_and_undo`
- `tests/test_mcp_writes.py:McpWriteTests.test_an_lt1_over_mcp_is_the_athletes_own_and_its_origin_stays_read_only`
- `tests/test_mcp_writes.py:McpWriteTests.test_zones_are_saved_and_tracked_and_a_replace_stays_in_the_app`
- `backend/athlete/threshold_change.py:ThresholdChange.pending_previews`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_kept_zone_preview_waits_in_zonen_und_schwellen_until_taken_over`
- `tests/test_coach_profile_update.py:CoachProfileUpdateTests.test_thresholds_come_only_from_a_schreibend_mcp_call`

### Requirement: MD22 Further local writes over MCP
The system SHALL offer to `full` credentials only (athlete 2026-12-05, #4594), each as one budgeted write of its tool's domain with receipt and undo and never a delete: `save_equipment` (create and edit), `assign_activity_equipment` and `log_equipment_maintenance`. Retiring equipment (`status` archived, `action` delete) is a delete no MCP credential confirms, and a kind's default rule stays in the app.

#### Scenario: Equipment over MCP
- **WHEN** a `full` credential creates or edits equipment, assigns it to a session or planned unit, or logs maintenance
- **THEN** each call is one profile-domain write with a receipt, a change-history row sourced `mcp:<credential id>` and an undoable turn; a `read` credential's call is denied and writes nothing

#### Scenario: Retiring equipment
- **WHEN** a `full` credential archives or deletes equipment, in any spelling the app reads the same way
- **THEN** it is denied with `impact_not_confirmed` and nothing is written

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/tool_specs.py:MCP_SCOPES`
- `tests/test_mcp_writes.py:McpWriteTests.test_equipment_is_kept_over_mcp_and_retiring_it_stays_in_the_app`
- `tests/test_coach_write_gate.py:McpFullTierTests.test_a_tool_without_the_scope_is_denied_for_a_read_credential`

### Requirement: MD12 MCP write surface and its limits
The system SHALL offer to `full` credentials ("Schreibend", #4519) the local write tools whose spec names the `full` MCP scope, `lookup_food` and `calculate_food_nutrition` within 30 calls per hour across all credentials, and a provider refresh only as MD15 caps it; `read` credentials SHALL keep the read surface only, and a write SHALL re-check its credential under the process-wide write lock.

#### Scenario: Scope split
- **WHEN** a `read` and a `full` credential list tools
- **THEN** only the `full` credential sees the write and external food tools, and a `read` credential's write call fails with `tool_scope_denied` without effect

#### Scenario: External food limit
- **WHEN** the 31st `lookup_food` or `calculate_food_nutrition` call arrives within an hour
- **THEN** it is refused as rate limited and nothing is looked up

#### Scenario: Private arguments
- **WHEN** a client sends keys starting with `_` other than the top-level `_request`, at any depth (for example a plan unit's `_computed_hard`)
- **THEN** the server drops them before the Coach's tool sees the call

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_surface.py:McpCoachSurface`
- `backend/coach/mcp_writes.py:McpWriteService._rate_limited`
- `backend/coach/tool_specs.py:MCP_SCOPES`
- `tests/test_mcp.py:SurfaceTests.test_unoffered_tools_fail_without_effect`
- `tests/test_mcp.py:SurfaceTests.test_write_tools_go_to_the_write_path_with_server_set_fields_hidden`
- `tests/test_mcp_writes.py:McpWriteTests.test_external_food_calls_are_limited_per_hour`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_revoked_credential_writes_nothing`

### Requirement: MD23 Product upkeep over MCP
The system SHALL offer to `full` credentials only (athlete 2026-12-05, #4595) `fill_nutrition_product_gaps` and the `favorite` action of `manage_nutrition_products`: a gap fill writes only empty fields and never replaces a known value, a bulk gap fill is capped and snapshotted (`MCP_FULL_ALLOWED`), and every other action of the product tool is denied (`MCP_FULL_ACTIONS`).

#### Scenario: Bulk gap fill
- **WHEN** a `full` credential fills gaps of two products in one call, or of a second product within the open MCP turn (the tool's per-turn threshold)
- **THEN** only empty fields change, the call spends one bulk of the shared rolling cap and one nutrition write, runs in a turn of its own with an undo snapshot of the touched `nutrition_products` rows, its receipt is undoable, the whole-turn undo restores the rows as they were, and the fourth call within 24 hours is denied with `cap_exceeded`

#### Scenario: Single product
- **WHEN** the first product of an open MCP turn is filled
- **THEN** it is an ordinary nutrition write with receipt and undo

#### Scenario: Favourite and other actions
- **WHEN** a `full` credential marks a product as favourite
- **THEN** it is saved with a receipt (no undo: the flag is no history record), while archive, forget, clean-up, any new action stay without effect and nothing is written

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/write_gate.py:MCP_FULL_ACTIONS`
- `backend/coach/mcp_snapshots.py:capture`
- `tests/test_mcp_writes.py:McpWriteTests.test_product_gaps_fill_as_one_capped_bulk_that_undoes_from_its_snapshot`
- `tests/test_mcp_writes.py:McpWriteTests.test_only_the_favorite_action_of_the_product_tool_is_offered`

### Requirement: MD24 Unit refinement over MCP
The system SHALL offer to `full` credentials only (athlete 2026-12-05, #4596) `classify_calendar_event`, `split_activity_session`, `merge_activity_sessions` and `rename_activity_route`, each as one budgeted write of its tool's domain with a receipt and never a delete: deleting a session stays in the app, and a classification that removes decisions is denied (`MCP_FULL_NO_CLEAR`).

#### Scenario: Classification
- **WHEN** a `full` credential classifies one occurrence of an event with `impact` block, short, easy or none
- **THEN** the decision is stored with a receipt and one planning write, while `impact` null and `series` true are denied with `impact_not_confirmed` and the stored decisions stay

#### Scenario: Undo of a decision and a route name
- **WHEN** a turn holds a calendar decision or a route rename, which are no change-history records
- **THEN** the turn is listed without whole-turn undo, while split and merge are history records with undo

#### Scenario: Sessions and route
- **WHEN** a `full` credential splits a recording off a session, merges two sessions or renames a route
- **THEN** each is one profile write with a receipt (split and merge undoable), and deleting a session is denied and writes nothing

Evidence:
- `backend/coach/write_gate.py:MCP_FULL_NO_CLEAR`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_calendar_event_is_classified_but_its_decision_is_never_cleared`
- `tests/test_mcp_writes.py:McpWriteTests.test_sessions_are_split_merged_and_a_route_renamed_without_a_delete`

### Requirement: MD25 Own undo over MCP
The system SHALL offer `undo_training_change` to `full` credentials only (athlete 2026-12-05, #4597) for the credential's own changes: one change (history source `mcp:<id>`, never a creation) or one own MCP turn whose writes are all tracked and that created no record, each as a preview without a Coach proposal and then an apply that returns the preview's `confirm` digest.

#### Scenario: Preview then apply
- **WHEN** a `full` credential previews the undo of its own change or turn and applies it with the preview's digest
- **THEN** the records are restored with a receipt of its own turn, and an apply without the digest, with another one, of a creation, of another credential's change or turn, of a turn with an untracked write, or of what is undone already is refused and writes nothing

#### Scenario: Budget and history
- **WHEN** a client previews and applies undos
- **THEN** they count no record of the turn and spend the `undo` domain's own daily budget (20 writes), no other domain's, an undo that would end a reported illness is refused, and `list_change_history` entries carry a value-free `line` (kind and action)

Evidence:
- `backend/coach/mcp_undo.py:McpUndoService`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_credential_undoes_its_own_change_with_a_bound_preview`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_credential_undoes_its_own_tracked_turn_with_a_bound_preview`

### Requirement: MD13 MCP results under the client's output cap
The system SHALL keep every MCP read result under 60,000 characters (about 20,000 tokens at 3 characters each, below Claude Code's default `MAX_MCP_OUTPUT_TOKENS` of 25,000), so a locked-down client that may not read spill files gets the whole answer; per-sample streams SHALL be omitted by default, every omitted part SHALL name the section and page that read it, and the in-app Coach's results SHALL stay unchanged (#4401).

#### Scenario: Session analysis under the cap
- **WHEN** an MCP client reads the coaching context, the activity detail, the nutrition day and the training report of a long run with laps and fuelling
- **THEN** each result stays under 60,000 characters, the activity detail omits only its streams, and the analysis, zones, laps, comparable sessions, fuelling advice and the session intake's carbohydrates are in the results

#### Scenario: Omitted part
- **WHEN** a result would exceed the budget or holds a part read only on request
- **THEN** that part is replaced by `{"omitted": true, "section": "<path>"}` and listed in `mcp_paging` with how to read it: the same tool and arguments plus `section` and, for a list, `page`

#### Scenario: Nutrition range and energy windows
- **WHEN** a client reads `read_nutrition` for a range of up to 31 days, or with `energy` true
- **THEN** the range gives every day's totals in one result, with each day's entries as an omitted section when they would pass the budget, and the energy read lists in `window_basis` each of the 12 windows' days, complete days, weigh-ins, weighed TDEE with its band or the reason it has none, the stores' deficit, and each source's raw total with its signed error against that TDEE, read-only for every scope

#### Scenario: Pages of a list
- **WHEN** a client reads a list section page by page
- **THEN** each page stays under the budget, names its item `range`, `pages` and `next_page`, pages split by item count so parallel streams align, and an unknown section or page answers an error

#### Scenario: Call order
- **WHEN** a client loads a coaching text over MCP
- **THEN** it names the session-analysis calls in the order that keeps each result small and says to read an omitted part only when the answer needs it

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_surface.py:bounded_result`
- `backend/coach/mcp_surface.py:MCP_SIZE_NOTE`
- `tests/test_mcp.py:ResultSizeTests.test_a_session_analysis_reads_every_fact_under_the_cap`
- `tests/test_mcp.py:ResultSizeTests.test_large_parts_become_sections_with_pages`
- `tests/test_mcp.py:ResultSizeTests.test_a_nutrition_range_gives_every_day_total_in_one_result`
- `tests/test_energy_view.py:EnergyViewTests.test_a_window_without_an_estimate_has_no_error`

### Requirement: MD16 Task-keyed context packs
The system SHALL offer every MCP credential the read tool `read_context_pack` with the tasks `session_analysis`, `week_planning`, `meals`, `checkin`, `progress_review`, `adjust_week`, `race` and `briefing` (#4401, #4586, #4587, #4585): one deterministic pack per task from the local reads, with `pack_version`, the task's facts and the tools that read more, at most 60,000 characters for a typical day, without an in-app Coach turn, request classification or `_request` envelope.

#### Scenario: Session analysis pack
- **WHEN** a client reads the `session_analysis` pack of a session, or of the newest one without a reference
- **THEN** it gets the session's analysis, zones, laps, report checks, comparable sessions, planned targets and units, weather, fuelling advice, recovery before and that session's intake with its carbohydrates, the profile and recovery, and no streams; an ambiguous or unknown reference returns the candidates

#### Scenario: Week planning pack
- **WHEN** a client reads the `week_planning` pack, with a day of the week or none for next week
- **THEN** it gets the week's Monday to Sunday with the planned units of exactly that week and the last 4 whole weeks' block review (planned versus done, intensity, key sessions), and as of today the planning brief, competitions, plans, calendar, current performance, recovery and daily planning context

#### Scenario: Meals and check-in packs
- **WHEN** a client reads the `meals` pack of a day or of today, or the `checkin` pack of today (another day answers an error)
- **THEN** the meals pack holds the day's diary, its energy card, the last 7 days' summaries and the saved products, and the check-in pack holds recovery, the daily planning context, the day's planned units, recent sessions, recent feedback and weather

#### Scenario: Unknown task
- **WHEN** a client names another task or an invalid date
- **THEN** the call answers an error and reads nothing

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_packs.py:McpContextPacks`
- `backend/planning/race_readiness.py:race_readiness`
- `backend/performance/briefing.py:briefing`
- `tests/test_mcp.py:ResultSizeTests.test_the_briefing_pack_names_every_kind_of_open_item`
- `tests/test_mcp.py:ResultSizeTests.test_the_race_pack_holds_every_fact_of_the_race`
- `tests/test_mcp.py:ResultSizeTests.test_the_race_pack_chooses_the_competition_and_names_gaps`
- `backend/coach/mcp_surface.py:McpCoachSurface.call`
- `tests/test_mcp.py:ResultSizeTests.test_a_session_analysis_reads_every_fact_under_the_cap`

### Requirement: MD17 MCP-native skills and coaching texts
The system SHALL serve the skills as version 13 (`metadata.version` in the frontmatter, each file with its sha256 digest), each starting with its context pack (`threshold-estimates`: its read tool), and SHALL keep the skills, prompts and playbooks free of tools MCP does not offer and of the in-app envelope: a Coach rule naming such a tool is left out, or reworded where it still holds over MCP (#4401).

#### Scenario: Offered tools only
- **WHEN** any skill file, prompt or playbook text is read over MCP
- **THEN** every Coach tool it names is offered over MCP (or is `get_coaching_playbook` or `read_context_pack`), and it never names `clarify_coach_request`, `cancel_coach_request` or `source_message_ids`

#### Scenario: Review and week adjustment packs
- **WHEN** a client reads the `progress_review` pack (`days` 28, 42, 56 or 84, default 28) or the `adjust_week` pack (a day of the current week or none; another week answers an error)
- **THEN** the review pack holds the block review, the records set in the period, the threshold, zone and power meter changes with their dates, the body history, the energy view and the last tests, and the week pack holds the week's planned units and free days, the week's report (done per day, check-ins with illness), the plan progress, the leg-strength counts, recovery and daily planning context; each part is present or named in `projection`

#### Scenario: Race pack
- **WHEN** a client reads the `race` pack of a `competition_id`, or none for the next A race (else the next event)
- **THEN** it holds the race plan with pacing per section, fuelling and the caffeine proposal with the athlete's confirmed line (written in the app only), the stored race-day weather, season phase and weeks to go, the longest recent session against the race, the taper volume against the 40 to 60 % rule, the last result on a comparable distance, and the Garmin predictions and the experimental critical power fits as separate labelled sources, each present or named unavailable; an unknown id answers an error

#### Scenario: Briefing pack
- **WHEN** a client reads the `briefing` pack
- **THEN** it holds per kind of open item its count, up to 5 sample ids, the read tool and the screen that owns it (sessions without feedback, missed and moved units, threshold offers, stale thresholds, infection hint, sync conflicts, failed jobs, units not yet pushed, incomplete products, weigh-in gaps and a recorded skinfold gone stale, never one for skinfolds not yet recorded, maintenance due), and a kind no source answers is named `not_covered`, an unreadable one `unavailable`, never zero

#### Scenario: Pack first
- **WHEN** a client reads a skill's SKILL.md
- **THEN** it starts with `read_context_pack` and that skill's task (`threshold-estimates`: with its method, whose first step is `read_threshold_estimates`), and the frontmatter carries the current skill version (12)

#### Scenario: Rule kept in MCP wording
- **WHEN** a playbook rule asks the athlete via the in-app clarification tool
- **THEN** the MCP text asks the athlete directly with the same rule

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_surface.py:_offered_rules`
- `backend/coach/mcp_surface.py:SKILL_VERSION`
- `tests/test_mcp.py:SurfaceTests.test_playbooks_are_the_coach_texts_without_athlete_data`
- `tests/test_mcp.py:SurfaceTests.test_skills_and_prompts_name_only_offered_tools`

### Requirement: MD18 MCP diagnostics
The system SHALL report MCP use in the app diagnostics as counts only (#4401): calls per known tool, result sizes in character buckets, denials by reason, cap hits and protocol revisions since start, plus today's use of each domain budget and the skill version; never an argument, a result, a credential or text.

#### Scenario: Counted calls
- **WHEN** MCP clients list, call and are denied tools
- **THEN** the diagnostics `mcp` section counts each call under its tool name (an unknown name as `unknown`), its result size bucket, a denial under its reason and the request's protocol revision

#### Scenario: Budget use
- **WHEN** the diagnostics are read during a day with MCP writes
- **THEN** the `mcp` section names per domain the writes and records used and their budgets, read from `mcp_write_state`

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_writes.py:McpWriteService.budget_use`
- `backend/diagnostics/report.py:DiagnosticReportService`
- `backend/http_api/mcp.py:McpRoutes._counted`
- `backend/observability.py:McpUsageCounts`
- `tests/test_diagnostic_report.py:DiagnosticReportServiceTests.test_report_shape_counts_redaction_and_privacy`
- `tests/test_mcp.py:EndpointTests.test_initialize_lists_and_calls_read_tools`
- `tests/test_mcp_writes.py:McpWriteTests.test_the_daily_budget_holds_across_turns`

### Requirement: MD23 Two MCP access levels
The system SHALL offer exactly two MCP credential scopes (athlete decision 2026-12-04, #4519): `read` ("Lesend") and the writing scope `full` ("Schreibend", the former "Vollzugriff" of #4402); a stored credential of the former middle scope `read_write` SHALL only read and never be widened, and the diagnostics SHALL count the stored credentials per scope.

#### Scenario: A former middle-level credential reads only
- **WHEN** a stored `read_write` credential is listed, verified or calls a write
- **THEN** it is listed and verified as `read` with `narrowed: true` ("Lesend (früher Schreiben)" on its card), its tool list holds the read tools only, its write calls are denied, a new `read_write` credential is refused with 400, and the diagnostics' `mcp.credentials_by_scope` counts `read`, `full` and `read_write`

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_credentials.py:stored_scope_counts`
- `tests/test_mcp.py:test_a_former_read_write_credential_reads_only_and_none_is_created`
- `tests/provider-connections.test.cjs:a Schreibend credential shows its marked chip and its client`

### Requirement: MD14 Full-access MCP credential
The system SHALL offer the MCP scope `full` ("Schreibend", #4402, #4519): created with `APP_PASSWORD`, `confirm_full: true` and one client address inside `MCP_ALLOWED_NETWORKS`, several at a time (#4533), expiring after 30 idle days, never upgraded in place, and refused from any socket peer but its bound client before its last use is touched; under the write lock each call re-reads its scope and bound client from the store; a revoke cancels its queued jobs.

#### Scenario: Creating a full credential
- **WHEN** the athlete creates a `full` credential with the app password, the confirmation and a client address
- **THEN** it is stored with that client and listed with the marked "Schreibend" chip and its address; a create without the confirmation or address, with the label of an existing credential (409 `mcp_label_taken`), or with an address that is invalid, outside `MCP_ALLOWED_NETWORKS`, a default gateway, a trusted proxy, loopback or one of the server's own addresses fails with 400 or 409 and stores nothing

#### Scenario: Several full credentials share the limits
- **WHEN** two full credentials, each bound to its own client (two may share one address, never a label), write
- **THEN** the daily domain budgets and the rolling caps are spent jointly, never once per credential; each step names its credential, a call replays only that credential's own identical step, the turn's receipt keeps each writing credential's label so "Änderungen über MCP" names it after a revoke, and revoking one leaves the other's authority and queued jobs intact

#### Scenario: Bound to one client
- **WHEN** the full token is presented from a socket peer other than its bound address
- **THEN** it is refused with the same 401 answer and failed-auth bucket as a bad token, before the refund and the last-used touch, and the diagnostics count it as `wrong_peer`

#### Scenario: Unknown own addresses
- **WHEN** the server cannot determine any of its own addresses
- **THEN** a full credential is not created (503 `mcp_own_addresses`)

#### Scenario: Idle expiry
- **WHEN** a full credential is unused for 30 days
- **THEN** it authenticates nothing and is removed, while `read` and `read_write` keep 90 days

#### Scenario: Re-checked under the write lock
- **WHEN** a full credential's write call runs after the credential was revoked or expired, or from another socket peer than its bound client
- **THEN** the authority read from the store under the write lock is none, the call is refused with 401 and nothing is written

#### Scenario: Wrong peer told
- **WHEN** a valid full token arrives from another socket peer
- **THEN** besides the 401 an `mcp_action` push "Schreibender MCP-Zugang von fremder Adresse abgelehnt" is sent at most once an hour; a failed push never changes the answer

#### Scenario: Revoke cancels queued jobs
- **WHEN** the athlete revokes a credential whose calls queued sync or refresh jobs
- **THEN** under the write lock every such job that has not started fails with `credential_revoked` and can be retried only explicitly; a running job finishes but fails at its next claim if it returns to the queue, a finished one is left as it is, another credential's jobs stay queued, and a failed cancel keeps the record of the jobs

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_credentials.py:McpCredentialStore.authority_of`
- `backend/coach/mcp_credentials.py:McpCredentialStore.create`
- `backend/coach/mcp_credentials.py:McpCredentialStore.verify`
- `backend/coach/mcp_writes.py:McpWriteService.call`
- `backend/coach/mcp_writes.py:McpWriteService.cancel_jobs`
- `backend/http_api/mcp.py:McpRoutes._client_address`
- `backend/http_api/mcp.py:McpRoutes._credential`
- `backend/http_api/mcp.py:McpRoutes._revoke`
- `backend/sync/jobs.py:SyncJobStore.cancel_queued`
- `public/provider-connections.js:mcpCredentialRow`
- `tests/provider-connections.test.cjs:a Schreibend credential shows its marked chip and its client`
- `tests/test_mcp.py:test_a_former_read_write_credential_reads_only_and_none_is_created`
- `tests/test_mcp.py:CredentialStoreTests.test_a_full_credential_is_confirmed_and_bound`
- `tests/test_mcp.py:EndpointTests.test_a_full_credential_is_told_and_its_calls_carry_the_peer`
- `tests/test_mcp.py:EndpointTests.test_a_full_credential_names_an_allowed_client_and_is_bound_to_it`
- `tests/test_mcp.py:EndpointTests.test_settings_routes_create_list_and_revoke`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_full_sync_is_bounded_capped_announced_and_cancelled_on_revoke`
- `tests/test_mcp_writes.py:McpWriteTests.test_the_authority_is_read_from_the_store_with_its_bound_client`
- `tests/test_mcp_writes.py:McpWriteTests.test_several_full_credentials_share_the_limits_and_are_named`
- `tests/test_sync_jobs.py:SyncJobStoreTests.test_a_cancelled_running_job_fails_when_it_returns_to_the_queue`
- `tests/test_sync_jobs.py:SyncJobStoreTests.test_cancel_fails_only_jobs_that_have_not_started`

### Requirement: MD15 Full-scope caps, snapshots and visibility
The system SHALL cap a full credential's operations over a rolling 24 hours across credentials, reserved before the call runs or queues a job and never refunded: 3 bulk, 3 approvals, 4 syncs, 4 refreshes (#4402); SHALL bound its syncs before their cap is spent; SHALL snapshot the rows each bulk or named removing call changes; and SHALL push bulk calls, approvals, syncs with their counts and cap hits as `mcp_action` without a switch.

#### Scenario: Cap reached
- **WHEN** a full credential's bulk call or approval would pass its rolling 24-hour cap
- **THEN** it is denied before it runs with `cap_exceeded` and guidance naming the app, the diagnostics count the cap hit, an `mcp_action` push names it, and a bulk call's records count against the tool's own limits, not the domain record budget

#### Scenario: Undo snapshot
- **WHEN** a full credential's bulk call or named delete or archive commits
- **THEN** the rows it changed (as they were, and the digest of what it left) are kept under `mcp_snapshot:<turn>` with the receipt keeping only that reference and its sha256; an entry over 2 MiB, a turn over 4 MiB or a failed store refuses the call with nothing written; snapshots stay 30 days and the newest 3 always, and the local data purge deletes them with the key/value table

#### Scenario: Undo from the snapshot
- **WHEN** the athlete undoes an MCP turn with snapshotted calls
- **THEN** the rows and their remote links are restored newest call first, all-or-nothing, from the snapshot alone and never also from that call's change history, and the undo refuses when a row or its remote links changed since the call (an archived template without external id or link that the #3141 purge deleted meanwhile is restored), and with `snapshot_sync_running`, naming the sync, while a plan or competition sync job is queued or running; a single undo of one of that call's change-history entries afterwards fails without a write

#### Scenario: A bulk call's own turn
- **WHEN** a full credential's bulk, whole-plan or named removing call runs while an MCP turn is open, or another write follows it
- **THEN** the call opens and closes its own MCP turn, so a later untracked write or approval never makes its snapshot unreachable

#### Scenario: Visible afterwards
- **WHEN** a full credential's call is a step of an MCP turn
- **THEN** "Änderungen über MCP" lists, beyond the newest ten, the newest 50 undoable turns whose snapshot is still kept and counts the rest, and the card warns while a full credential exists and no device receives push

#### Scenario: Bounded sync
- **WHEN** a full credential runs `start_intervals_plan_sync`, `sync_competitions` or `push_strength_to_garmin`
- **THEN** it runs without a card at any date (#4432) only when a plan sync is `created` or `selected` and no repair, it carries at most 14 deletions at Intervals.icu and at most 7 removals of the app's own linked Garmin workouts, no unit it names is past the export horizon, hidden before today or a Garmin send before today or 14 or more days ahead (#4456), and no competition is in `conflict` (a competition sync sends the whole manifest and marks nothing `local_override`, so a race already at Intervals.icu ends in conflict for the app); otherwise it is refused with guidance naming the app before a job is queued, and the receipt and an `mcp_action` push name its created, changed and deleted counts

#### Scenario: Leftovers the server adds
- **WHEN** a full credential's Intervals.icu plan sync or Garmin send would also remove the provider leftovers of units deleted or replaced since (#4424)
- **THEN** it carries the nearest of them within the 14 or 7 limit left after what the client names; the rest waits for a sync in the app, counted as `left_for_app` in the receipt and named in the push, and the app's own sync carries all of them as before

#### Scenario: Illness pause sync
- **WHEN** a full credential's `apply_adaptive_replan` names `sync_illness_to_intervals` with `remote_write` and the `intervals_sync` scope (#4432)
- **THEN** it runs only where the approval runs without an illness decision, spends a sync and an approval of the caps before it runs, writes the new pause to Intervals.icu only after the local apply committed (a failed write keeps the apply and its receipt says so), and an `mcp_action` push names the approval and the pause's dates; `read_write` is refused

#### Scenario: Status of a queued job
- **WHEN** a `full` credential calls `get_sync_job`
- **THEN** it answers only for a job an MCP call queued (kept for a revoke, or a step of the open MCP turn), with its id, provider, type, status and progress, never its payload or provider text; any other job is refused with `sync_job_unknown`

#### Scenario: Sync and refresh caps
- **WHEN** a full credential's sync or refresh would pass 4 within 24 rolling hours
- **THEN** it is denied with `cap_exceeded` before a job is queued; a sync its bounds refuse spends nothing, a failed one still counts, a job retry by the sync worker counts nothing, and a refresh keeps its receipted step without a push or domain budget and never runs a full resync

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_snapshots.py:McpSnapshotStore.restore`
- `backend/coach/mcp_snapshots.py:McpSnapshotStore.store`
- `backend/coach/mcp_writes.py:McpWriteService._admit`
- `backend/coach/mcp_writes.py:McpWriteService._announce`
- `backend/coach/mcp_writes.py:McpWriteService._reserve`
- `backend/coach/mcp_writes.py:McpWriteService._sync_job`
- `backend/coach/mcp_writes.py:McpWriteService.recent_turns`
- `backend/coach/proposal_creation.py:CoachProposalCreationService.mcp_sync_bounds`
- `backend/coach/proposal_creation.py:_carried`
- `backend/coach/turn_undo.py:CoachTurnUndoService.undo`
- `backend/push/service.py:mcp_action`
- `backend/sync/authority.py:PlanningAuthorityService.verify_competition_manifest`
- `public/provider-connections.js:renderMcpCredentials`
- `tests/provider-connections.test.cjs:a turn names its time and access, and the card warns without a push device`
- `tests/test_coach_plan_sync_card_flow.py:McpFullSyncBoundsTests.test_a_garmin_send_reaches_only_the_next_14_days`
- `tests/test_coach_plan_sync_card_flow.py:McpFullSyncBoundsTests.test_a_far_future_unit_and_leftover_are_synced`
- `tests/test_coach_plan_sync_card_flow.py:McpFullSyncBoundsTests.test_a_garmin_removal_takes_only_own_workouts_up_to_seven`
- `tests/test_coach_plan_sync_card_flow.py:McpFullSyncBoundsTests.test_a_sync_in_its_window_runs_without_a_card_and_counts_its_effects`
- `tests/test_coach_plan_sync_card_flow.py:McpFullSyncBoundsTests.test_more_deletions_than_14_named_by_the_client_refuse_the_sync`
- `tests/test_coach_plan_sync_card_flow.py:McpFullSyncBoundsTests.test_past_units_are_refused_never_counted`
- `tests/test_coach_plan_sync_card_flow.py:McpFullSyncBoundsTests.test_the_nearest_14_intervals_leftovers_go_and_the_rest_waits`
- `tests/test_coach_plan_sync_card_flow.py:McpFullSyncBoundsTests.test_the_whole_competition_manifest_goes_unless_a_race_conflicts`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_bulk_call_keeps_its_own_turn_whatever_is_written_next`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_failed_illness_sync_keeps_the_local_apply_and_says_so`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_full_apply_syncs_its_new_illness_pause_with_its_dates`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_full_refresh_keeps_its_step_without_a_push_or_a_full_resync`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_full_sync_is_bounded_capped_announced_and_cancelled_on_revoke`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_replace_archives_the_one_named_plan_and_undoes_from_its_snapshot`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_snapshot_over_its_limit_refuses_the_call_before_any_write`
- `tests/test_mcp_writes.py:McpWriteTests.test_an_undo_refuses_a_plan_changed_since_and_keeps_everything`
- `tests/test_mcp_writes.py:McpWriteTests.test_single_undos_of_a_restored_bulk_call_fail_without_a_write`
- `tests/test_mcp_writes.py:McpWriteTests.test_snapshots_are_kept_30_days_and_always_the_newest_three`
- `tests/test_mcp_writes.py:McpWriteTests.test_the_rolling_caps_deny_before_running_and_tell_the_athlete`
- `tests/test_mcp_writes.py:McpWriteTests.test_the_sync_and_refresh_caps_deny_before_anything_is_queued`
- `tests/test_push.py:PushServiceTests.test_the_mcp_action_push_has_no_switch_and_is_always_sent`
- `tests/test_sync_competitions.py:CompetitionSyncReconcilerTests.test_an_unmarked_identity_match_ends_in_conflict_without_an_upsert`

### Requirement: MD20 Full-scope illness actions
The system SHALL let a `full` MCP credential override an illness block, end or shorten a reported illness in a check-in, and end an approved pause or approve the illness-return stage in a replan apply only when `illness_action` matches the effect the server derives from the stored before and after state (athlete decision 2026-12-01, #4432). All illness actions share a cap of 3 per rolling 24 hours, and each is pushed with its action and dates.

#### Scenario: Matching action
- **WHEN** a full call carries the `illness_action` that matches its derived effect within the cap
- **THEN** the action runs for that call only, an `mcp_action` push names it and its dates (for example "Über MCP: Krankheit beendet (07.09.–09.09.)"), its change history carries `mcp:<id>`, and the receipt's `illness_note` names an affected illness pause already synced to Intervals.icu

#### Scenario: Missing, mismatched or no effect
- **WHEN** the argument is missing, does not match the derived effect, has no illness effect, passes the cap, or comes from a reading credential or another tool
- **THEN** the call is refused and rolled back (`illness_action_mismatch`, `cap_exceeded`, or the unchanged `illness_not_confirmed`, `illness_clear_denied`, `illness_pause_end_denied`, `illness_return_denied`); a named attempt spends its cap slot also when refused, but a replan apply whose illness decision does not match the latest preview is refused before any slot is spent

#### Scenario: The illness end a check-in moves
- **WHEN** a check-in changes the last day from today on that the plan guard reads the illness as reported
- **THEN** a later or equal end is no illness effect, an end no later than the check-in day is `end`, and an earlier end still after it is `shorten`

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/change_history.py:record_change`
- `backend/coach/adaptive_apply.py:CoachAdaptiveApplyService._illness_effects`
- `backend/coach/adaptive_apply.py:CoachAdaptiveApplyService.check_mcp_illness`
- `backend/coach/mcp_surface.py:_mcp_schema`
- `backend/coach/mcp_writes.py:McpWriteService._admit`
- `backend/coach/mcp_writes.py:McpWriteService._illness_effect`
- `backend/planning/adaptive_preview_service.py:AdaptiveReplanPreviewService.pause_synced`
- `backend/planning/plan_guard_service.py:reported_until`
- `tests/test_adaptive_preview_service.py:AdaptiveReplanPreviewServiceTests.test_a_synced_pause_is_marked_and_found_by_its_window`
- `tests/test_change_history.py:ChangeHistoryTests.test_an_mcp_collection_stamps_every_source_it_records`
- `tests/test_coach_adaptive_apply.py:CoachAdaptiveApplyTests.test_a_named_illness_action_lifts_only_its_own_refusal`
- `tests/test_mcp.py:SurfaceTests.test_only_vollzugriff_is_offered_the_illness_action`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_named_end_ends_the_illness_once_capped_pushed_and_recorded`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_named_override_holds_for_its_own_call_only`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_named_shorten_keeps_the_illness_until_its_new_end`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_replan_illness_decision_is_capped_pushed_and_notes_a_synced_pause`
- `tests/test_mcp_writes.py:McpWriteTests.test_only_a_full_credential_names_an_illness_action_on_its_tools`
- `tests/test_plan_guard_service.py:PlanBriefTests.test_reported_until_is_the_last_day_from_today_the_illness_is_read`
- `tests/test_sync_adaptive.py:IllnessPauseSyncServiceTests.test_a_failing_sync_marker_keeps_the_remote_result`

### Requirement: MD19 Full-scope deletes and archives
The system SHALL let a `full` MCP credential use only the named removing (tool, action) pairs: a planned unit's delete change, a library archive, a plan archived by status, and meal, meal-template and competition deletes (athlete decision 2026-12-01, #4432). Each runs in its own MCP turn after a snapshot of its rows (a delete tool's by id), with no separate daily cap. Every other removing spelling and body, skinfold, feedback, zone and session deletes stay denied.

#### Scenario: A named delete
- **WHEN** a full credential calls one of the named removing pairs
- **THEN** it runs in its own turn after a snapshot, the removed rows are counted by kind from the snapshot diff in its transaction, and its receipt and an `mcp_action` push name the counts; the snapshot limits refuse it before any write, and the domain budgets still apply

#### Scenario: Restored as it was
- **WHEN** the athlete undoes an MCP delete turn of a competition, unit, template, meal or meal template before a sync carried it
- **THEN** the snapshot restores the row and its remote links and removes the competition's tombstone and its label, so a later sync deletes nothing remotely; a single undo of that call's change-history entry fails without a write

#### Scenario: Restored after a sync
- **WHEN** the athlete undoes an MCP delete or archive turn after a sync carried it to Intervals.icu or Garmin (#4438)
- **THEN** a unit or template that differs only in what a sync writes, or a competition whose tombstone the sync consumed, comes back unlinked and pending with only the remote copies that still exist, the undo counts the rows that lost a remote id or link and the next sync creates them again; a competition whose deletion the sync left alone while its event still exists comes back with its ids and link; any other change since still refuses the undo

#### Scenario: Restored after a Garmin refresh changed its copy
- **WHEN** the athlete undoes an MCP turn whose unit only changed its Garmin link since, which the removal or the automatic send after a Garmin refresh does (#4456)
- **THEN** the unit comes back as the turn found it with the Garmin copy Garmin holds now (the next refresh sends it again or removes it), and the undo counts it when that copy differs; the undo waits while a Garmin refresh is queued or running; any other change since still refuses the undo

#### Scenario: A sync names MCP deletes
- **WHEN** a full credential's sync carries deletions (#4438)
- **THEN** its receipt counts those that come from MCP deletes still in a snapshot (`mcp_deleted`) and names their MCP turns (`mcp_turns`), and its `mcp_action` push names that count and how many turns

#### Scenario: Evening digest
- **WHEN** a day holds any MCP delete or archive and the evening push check runs
- **THEN** an `mcp_action` push sums the removals of the day's turns not undone by kind, again when later removals change the counts, and opens the MCP card with its revoke

#### Scenario: Other spellings
- **WHEN** an MCP call uses any other removing spelling (a hard plan delete, a template delete, an alias, forget, cleanup, replace)
- **THEN** it is denied for every scope

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_snapshots.py:McpSnapshotStore.forget_removed`
- `backend/coach/mcp_snapshots.py:McpSnapshotStore.removals_by_turn`
- `backend/coach/mcp_snapshots.py:_require_no_sync`
- `backend/coach/mcp_snapshots.py:_unlinked`
- `backend/coach/mcp_snapshots.py:_garmin_free`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_garmin_link_the_refresh_removal_dropped_never_blocks_the_undo`
- `tests/test_mcp_writes.py:McpWriteTests.test_an_automatic_garmin_send_since_never_blocks_the_undo`
- `backend/coach/mcp_snapshots.py:capture`
- `backend/coach/mcp_snapshots.py:removed_counts`
- `backend/coach/mcp_writes.py:McpWriteService.recent_turns`
- `backend/coach/proposal_creation.py:CoachProposalCreationService.mcp_sync_bounds`
- `backend/coach/write_gate.py:MCP_FULL_DELETES`
- `backend/db/coach_store.py:kept_undoable_turns`
- `backend/db/snapshot_rows.py:restore_snapshot_row`
- `backend/push/events.py:mcp_digest_event`
- `tests/test_coach_write_gate.py:McpFullTierTests.test_only_the_named_removing_pairs_pass_and_only_for_full`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_competition_delete_restores_its_links_without_tombstone_or_label`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_competition_deleted_and_synced_comes_back_unlinked_and_is_sent_again`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_competition_delete_the_sync_skipped_comes_back_linked`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_failed_sync_of_a_unit_delete_is_not_told_as_removed_there`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_named_meal_delete_runs_alone_and_undoes_only_from_its_snapshot`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_unit_deleted_and_synced_comes_back_unlinked_and_an_edit_refuses`
- `tests/test_mcp_writes.py:McpWriteTests.test_an_archived_template_purged_meanwhile_comes_back_from_the_snapshot`
- `tests/test_mcp_writes.py:McpWriteTests.test_named_plan_removals_count_by_kind_and_other_spellings_stay_denied`
- `tests/test_push.py:PushChecksTests.test_the_mcp_digest_is_told_in_the_evening_and_again_on_new_removals`
- `tests/test_push.py:PushServiceTests.test_the_evening_digest_names_the_days_mcp_removals_by_kind`

### Requirement: MD22 MCP is the only coaching path, and the app works without it
The app SHALL contain no model provider client, model selection or chat. Coaching runs only in the athlete's MCP client over the MCP endpoint. Every MCP tool that reads or writes athlete data SHALL have a UI path, or the athlete has dropped the function explicitly; the deterministic facts a read tool computes SHALL be visible in the UI.

#### Scenario: No in-app Coach
- **WHEN** the athlete opens the app
- **THEN** it opens on the Kalender, the bottom navigation has Kalender, Analyse, Ernährung and Mehr, no screen offers a chat, a model choice, an API key field or a "Mit Coach besprechen" button, and `/api/chat/*` and `/api/coach/*` answer 404

#### Scenario: Parity is checked
- **WHEN** a tool spec with an MCP scope is added or changed
- **THEN** the parity test fails unless `docs/ui-coach-parity.md` names its UI place and an existing route; the values `MCP only` and `neither` are allowed only for the gaps `OPEN_GAPS` names (each with its issue, and `OPEN_GAPS` is empty before phase 6), and a function the athlete dropped has neither a row nor a tool

#### Scenario: Analysis facts are visible
- **WHEN** `session_report` gains a check or the plan guard gains a finding code
- **THEN** the parity test fails until the UI's finding map gives it a German label, so session details ("Befunde") and the Kalender ("Plan-Prüfung", receipts) show it

#### Scenario: The Coach texts stay one source
- **WHEN** an MCP client loads a playbook or the core coaching text
- **THEN** it comes from the module that used to feed the in-app Coach (`backend/coach/prompt.py`, `playbooks.py`, the dialogue rules and the morning check-in text, moved out of the removed turn modules), unchanged in content apart from the in-app-only passages the design names

#### Scenario: The context builder serves MCP
- **WHEN** an MCP client calls `read_coach_context`
- **THEN** the context comes from the same context service and selection with the same source labels, untrusted-data marking and per-task size budgets that the in-app Coach had, and the budget test runs on the MCP result

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/mcp_surface.py` (imports `dialogue.INSTRUCTIONS`, `auto_turns.MORNING_MESSAGE`, `prompt.COACH_PROMPT`)
- `docs/ui-coach-parity.md`
- `tests/test_api_routes_doc.py` (parity matrix guard)
- `tests/test_coach_context_budget.py`
