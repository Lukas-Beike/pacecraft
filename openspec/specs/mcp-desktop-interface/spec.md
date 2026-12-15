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
The system SHALL offer over MCP only Coach dialogue tools whose spec names an MCP scope, plus the static `get_coaching_playbook`, with the Coach's names and schemas except that the `_request` envelope omits `source_message_ids`, `remote_write` and `sync_scope`, which the server sets; `tools/call` SHALL run the Coach execution service and dispatch.

#### Scenario: New or unknown tool
- **WHEN** a tool spec names no MCP scope, or a call names a tool not offered to the credential
- **THEN** the tool is not listed and its call fails with `tool_scope_denied` without effect

#### Scenario: One contract
- **WHEN** the MCP tool list is built
- **THEN** each offered schema equals its Coach dialogue schema apart from the three envelope fields

#### Scenario: Scope `read`
- **WHEN** a `read` credential lists tools
- **THEN** only local read tools are listed; no external food lookup, provider job or write is offered

Evidence: `backend/coach/mcp_surface.py`, `backend/coach/tool_specs.py:MCP_SCOPES`; `tests/test_mcp.py`, `tests/test_mcp_tool_scenarios.py`.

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
The system SHALL expose the Coach's static nutrition coaching knowledge over MCP as prompts and through the read tool `get_coaching_playbook`, produced by the Coach's own prompt and playbook functions plus one fixed MCP note, containing no athlete data.

#### Scenario: Same text as the Coach
- **WHEN** `prompts/get` or `get_coaching_playbook` is called
- **THEN** the text equals the Coach's nutrition playbook, its meal-planning parts (`meal_planning`, #5022, and `meal_planning_checks`, #4997) or the core prompt, followed by the fixed MCP note, and no copy of the playbook exists for MCP

#### Scenario: Skills extension
- **WHEN** a client calls `skills/list`, `skills/get` or `resources/read` for a `skill://` URI
- **THEN** it gets the skills `meal-logging` and `meal-planning` (#5022), each a SKILL.md with `name` and `description` frontmatter plus `coach-rules.md`, every file listed with its `sha256:` digest and byte size and built from the Coach's own texts; an unknown URI answers `-32602`, and no skill changes a guard

#### Scenario: No athlete data
- **WHEN** the coaching texts are built for a seeded athlete
- **THEN** they are built without database access and contain no value from the athlete's records

Evidence: `backend/coach/mcp_surface.py`, `backend/coach/playbooks.py`, `backend/coach/prompt.py`; `tests/test_coach_playbooks.py`, `tests/test_mcp.py`.

### Requirement: MD10 Nutrition and body over MCP
The system SHALL let an MCP client read nutrition, body values and the profile through the Coach's own read tools and playbook, and let a `full` credential log and edit meals, templates and products, enter body values and edit the profile through the Coach's write tools and gate; deletes and bulk changes SHALL run only as MD15 and MD19 bound them, and every other one SHALL stay in the app. Training, plans and sessions are not offered; they live in Intervals.icu (#4866).

#### Scenario: Nutrition read
- **WHEN** a `read` credential reads nutrition
- **THEN** it gets the diary, saved products and templates, targets and the energy card, and no external food lookup is offered

#### Scenario: Meal logging
- **WHEN** a `full` credential logs or edits a meal
- **THEN** it may look up foods within 30 calls per hour, the entry is saved with its receipt, and a delete of a product is denied; an entry or template is removed only as MD19 names it

Evidence: `backend/coach/read_tools.py`, `backend/coach/athlete_record_tools.py`; `tests/test_mcp_tool_scenarios.py`, `tests/test_coach_tool_coverage.py`.

### Requirement: MD4 Guard tiers over MCP
The system SHALL check every MCP write with the Coach write gate by the credential's scope alone, denying every write of a Lesend credential and admitting for a Schreibend one the offered local writes and the weight and body-fat push to Garmin and Wahoo (#3403/#3559); deletes, archives, bulk writes, remote writes, approvals and syncs beyond what `MCP_FULL_ALLOWED` and `MCP_FULL_DELETES` name (MD14, MD15, MD19) SHALL be denied.

#### Scenario: Ordinary local write
- **WHEN** a `full` credential calls an offered local write with valid scope and objects
- **THEN** it runs in the Coach's transaction and returns the Coach result with a receipt

#### Scenario: Removing or bulk call
- **WHEN** an offered tool's call archives, deletes or replaces records, or is a bulk call, that no table names
- **THEN** it is denied with `impact_not_confirmed`, nothing is written, and the guidance names the Fuelcraft app; no count of writes or records makes a call bulk

#### Scenario: Guards keyed on an athlete-started turn
- **WHEN** a call needs what an athlete's message or a classifier once confirmed (full resync, an unnamed sync, delete or bulk change)
- **THEN** an MCP call is denied by the gate, which reads no wording

#### Scenario: Body entry over MCP
- **WHEN** an MCP call saves a new entered weight, body fat or skinfold value for a day within the last 30 days
- **THEN** it is saved with its receipt and sends that day to Garmin and the weight to Wahoo exactly like an entry in the app, the receipt shows the push line and the turn's undo behaves like the app undo; replacing an existing measurement is denied and nothing else is written remotely

#### Scenario: Body entry outside the retry window
- **WHEN** an MCP call saves a body value for a day before the last 30 days or in the future
- **THEN** it is denied with `body_date_outside_window` and a message naming the 30 days and the app, because the Garmin undo retry covers only 30 days

#### Scenario: Clearing fields
- **WHEN** an MCP call clears fields of a record
- **THEN** it counts as a tracked edit with its receipt and undo, not as a delete

Evidence: `backend/coach/write_gate.py:check_write`, `backend/coach/mcp_writes.py`; `tests/test_coach_write_gate.py`, `tests/test_mcp_writes.py`.

### Requirement: MD5 One MCP turn, receipts and undo
The system SHALL group all MCP writes into one server-owned turn that opens with a write and closes after 30 minutes without one or when its whole-turn undo runs, stored as a `coach_commands` row with the Coach's effect-key replay and change summary.

#### Scenario: Receipt per write
- **WHEN** an MCP write commits
- **THEN** its result carries `receipt` with the MCP turn id, the change labels and `undoable`, and its change history rows carry the source `mcp:<credential id>`

#### Scenario: Many writes
- **WHEN** several credentials write, or writes continue after a turn closed
- **THEN** they share the one open turn, and no count of writes or records in a turn or a day denies a call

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
- `public/provider-connections.js:mcpTurnRow`
- `tests/provider-connections.test.cjs:the MCP card lists recent operations with the Coach receipt line and names`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_local_write_runs_with_a_receipt_and_its_mcp_source`
- `tests/test_mcp_writes.py:McpWriteTests.test_an_identical_call_is_replayed_within_the_turn`
- `tests/test_mcp_writes.py:McpWriteTests.test_records_written_via_mcp_are_named_in_the_coach_context`
- `tests/test_mcp_writes.py:McpWriteTests.test_no_count_of_writes_in_a_day_or_a_turn_denies_a_write`
- `tests/test_mcp_writes.py:McpWriteTests.test_the_turn_closes_after_idle_time_and_after_its_undo`

### Requirement: MD21 Profile over MCP
The system SHALL offer `update_profile` to `full` credentials only; it edits the profile fields as in the app and never weight, body fat or any training value, which the app does not store.

#### Scenario: Profile edit
- **WHEN** a `full` credential calls `update_profile` with the current expected values
- **THEN** only the named fields change with a receipt and undo; a stale expected value rejects the whole batch

Evidence: `backend/coach/profile_update.py:CoachProfileUpdateService.apply`; `tests/test_coach_profile_update.py`, `tests/test_mcp_writes.py`.

### Requirement: MD12 MCP write surface and its limits
The system SHALL offer to `full` credentials ("Schreibend", #4519) the local write tools whose spec names the `full` MCP scope, `lookup_food` and `calculate_food_nutrition` within 30 calls per hour across all credentials, and a normal provider refresh; `read` credentials SHALL keep the read surface only, and a write SHALL re-check its credential under the process-wide write lock.

#### Scenario: Scope split
- **WHEN** a `read` and a `full` credential list tools
- **THEN** only the `full` credential sees the write and external food tools, and a `read` credential's write call fails with `tool_scope_denied` without effect

#### Scenario: External food limit
- **WHEN** the 31st `lookup_food` or `calculate_food_nutrition` call arrives within an hour
- **THEN** it is refused as rate limited and nothing is looked up

#### Scenario: Private arguments
- **WHEN** a client sends keys starting with `_` other than the top-level `_request`, at any depth
- **THEN** the server drops them before the Coach's tool sees the call

Evidence: `backend/coach/mcp_writes.py:McpWriteLimits`; `tests/test_mcp_writes.py`.

### Requirement: MD23 Product upkeep over MCP
The system SHALL offer to `full` credentials only (athlete 2026-12-05, #4595) `fill_nutrition_product_gaps` and the `favorite` action of `manage_nutrition_products`: a gap fill writes only empty fields and never replaces a known value, a bulk gap fill is snapshotted (`MCP_FULL_ALLOWED`), and every other action of the product tool is denied (`MCP_FULL_ACTIONS`).

#### Scenario: Bulk gap fill
- **WHEN** a `full` credential fills gaps of two products in one call, or of a second product within the open MCP turn (the tool's per-turn threshold)
- **THEN** only empty fields change, the call runs in a turn of its own with an undo snapshot of the touched `nutrition_products` rows, its receipt is undoable, and the whole-turn undo restores the rows as they were

#### Scenario: Single product
- **WHEN** the first product of an open MCP turn is filled
- **THEN** it is an ordinary nutrition write with receipt and undo

#### Scenario: Favourite and other actions
- **WHEN** a `full` credential marks a product as favourite
- **THEN** it is saved with a receipt (no undo: the flag is no history record), while archive, forget, clean-up, any new action stay without effect and nothing is written

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/coach/write_gate.py:MCP_FULL_ACTIONS`
- `backend/coach/mcp_snapshots.py:capture`
- `tests/test_mcp_writes.py:McpWriteTests.test_product_gaps_fill_as_one_bulk_that_undoes_from_its_snapshot`
- `tests/test_mcp_writes.py:McpWriteTests.test_only_the_favorite_action_of_the_product_tool_is_offered`

### Requirement: MD25 Own undo over MCP
The system SHALL offer `undo_training_change` to `full` credentials only (athlete 2026-12-05, #4597) for the credential's own changes: one change (history source `mcp:<id>`, never a creation) or one own MCP turn whose writes are all tracked and that created no record, each as a preview without a Coach proposal and then an apply that returns the preview's `confirm` digest.

#### Scenario: Preview then apply
- **WHEN** a `full` credential previews the undo of its own change or turn and applies it with the preview's digest
- **THEN** the records are restored with a receipt of its own turn, and an apply without the digest, with another one, of a creation, of another credential's change or turn, of a turn with an untracked write, or of what is undone already is refused and writes nothing

#### Scenario: Records and history
- **WHEN** a client previews and applies undos
- **THEN** they count no record of the turn and `list_change_history` entries carry a value-free `line` (kind and action)

- `backend/coach/mcp_undo.py:McpUndoService`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_credential_undoes_its_own_change_with_a_bound_preview`
- `tests/test_mcp_writes.py:McpWriteTests.test_a_credential_undoes_its_own_tracked_turn_with_a_bound_preview`

### Requirement: MD13 MCP results under the client's output cap
The system SHALL keep every MCP read result under 60,000 characters (about 20,000 tokens at 3 characters each, below Claude Code's default `MAX_MCP_OUTPUT_TOKENS` of 25,000), so a locked-down client that may not read spill files gets the whole answer; every omitted part SHALL name the section and page that read it (#4401).

#### Scenario: Omitted part
- **WHEN** a result would exceed the budget or holds a part read only on request
- **THEN** that part is replaced by `{"omitted": true, "section": "<path>"}` and listed in `mcp_paging` with how to read it: the same tool and arguments plus `section` and, for a list, `page`

#### Scenario: Nutrition range and energy windows
- **WHEN** a client reads `read_nutrition` for a range of up to 31 days, or with `energy` true
- **THEN** the range gives every day's totals in one result, with each day's entries as an omitted section when they would pass the budget, and the energy read lists in `window_basis` each of the 12 windows' days, complete days, weigh-ins, weighed TDEE with its band or the reason it has none, the stores' deficit, and each source's raw total with its signed error against that TDEE, read-only for every scope

#### Scenario: Pages of a list
- **WHEN** a client reads a list section page by page
- **THEN** each page stays under the budget, names its item `range`, `pages` and `next_page`, and an unknown section or page answers an error

Evidence: `backend/coach/mcp_surface.py`; `tests/test_mcp.py`.

### Requirement: MD16 Task-keyed context packs
The system SHALL offer every MCP credential the read tool `read_context_pack` with the tasks `meals`, `weeks`, `sources`, `plan` and `shopping` (#4401, #4866, #4914, #4924, #4932, #4933): one deterministic pack from the local reads, with `pack_version`, the task's facts and the tools that read more, at most 60,000 characters for a typical day or a year of weeks or sources, without an in-app Coach turn, request classification or `_request` envelope.

#### Scenario: Meals pack
- **WHEN** a client reads the `meals` pack of a day or of today
- **THEN** the pack holds the day's diary, its energy card, the last 7 days' summaries, the saved products, the profile and the body section

#### Scenario: Weeks pack
- **WHEN** a client reads the `weeks` pack of 28, 91, 182 or 365 closed days
- **THEN** each calendar week holds Verlauf's intake, own expenditure and balance means with their day counts, the macros, the week's mean weight and body fat and its energy availability, and the pack adds the low-EA streaks, the period's deficit card and own expenditure and Körper's weight and body fat `edge_means`

#### Scenario: Sources pack
- **WHEN** a client reads the `sources` pack of 28, 91, 182 or 365 closed days
- **THEN** for kcal, carbohydrate, protein, fibre and salt it holds the period's total (the sum of the days' exact values; the diary's per-day rounding of fibre and salt may differ by up to 0.05 g a day) and the top 10 products by share, each with its sum, share, number of meals, usual amount and the share from estimated meals, one row "ohne Produkt" for every component without a product, and the count of meals whose value is unknown

#### Scenario: Plan pack
- **WHEN** a client reads the `plan` pack
- **THEN** it holds today to today + 7 with each day's targets and planned sessions, today's intake so far, the usual meals of the last 28 days, the saved meals, the saved products and the profile

#### Scenario: Unknown task
- **WHEN** a client names another task or an invalid date
- **THEN** the call answers an error and reads nothing

Evidence: `backend/coach/mcp_packs.py`; `backend/nutrition/weekly_review.py`; `backend/nutrition/nutrient_sources.py`; `backend/nutrition/meal_plan.py`; `tests/test_mcp.py`; `tests/test_weekly_review.py`; `tests/test_nutrient_sources.py`; `tests/test_nutrition_meal_plan.py`.

### Requirement: MD17 MCP-native skills and coaching texts
The system SHALL serve the skill as version 15 (`metadata.version` in the frontmatter, each file with its sha256 digest), starting with its context pack, and SHALL keep the skills, prompts and playbooks free of tools MCP does not offer and of the in-app envelope (#4401).

#### Scenario: Offered tools only
- **WHEN** any skill file, prompt or playbook text is read over MCP
- **THEN** every Coach tool it names is offered over MCP (or is `get_coaching_playbook` or `read_context_pack`), and it never names `clarify_coach_request`, `cancel_coach_request` or `source_message_ids`

#### Scenario: Pack first
- **WHEN** a client reads the SKILL.md of `meal-logging`
- **THEN** it starts with `read_context_pack` and the task `meals`, and the frontmatter carries the current skill version (15)

#### Scenario: Rule kept in MCP wording
- **WHEN** a playbook rule asks the athlete via the in-app clarification tool
- **THEN** the MCP text asks the athlete directly with the same rule

Evidence: `backend/coach/mcp_surface.py:SKILL_VERSION`; `tests/test_mcp.py`, `tests/test_coach_playbooks.py`.

### Requirement: MD18 MCP diagnostics
The system SHALL report MCP use in the app diagnostics as counts only (#4401): calls per known tool, result sizes in character buckets, denials by reason, cap hits (rate-limited calls) and protocol revisions since start, plus the skill version; never an argument, a result, a credential or text.

#### Scenario: Counted calls
- **WHEN** MCP clients list, call and are denied tools
- **THEN** the diagnostics `mcp` section counts each call under its tool name (an unknown name as `unknown`), its result size bucket, a denial under its reason and the request's protocol revision

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/diagnostics/report.py:DiagnosticReportService`
- `backend/http_api/mcp.py:McpRoutes._counted`
- `backend/observability.py:McpUsageCounts`
- `tests/test_diagnostic_report.py:DiagnosticReportServiceTests.test_report_shape_counts_redaction_and_privacy`
- `tests/test_mcp.py:EndpointTests.test_initialize_lists_and_calls_read_tools`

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

#### Scenario: Several full credentials
- **WHEN** two full credentials, each bound to its own client (two may share one address, never a label), write
- **THEN** each step names its credential, a call replays only that credential's own identical step, the turn's receipt keeps each writing credential's label so "Änderungen über MCP" names it after a revoke, and revoking one leaves the other's authority and queued jobs intact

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
- `tests/test_mcp_writes.py:McpWriteTests.test_the_authority_is_read_from_the_store_with_its_bound_client`
- `tests/test_mcp_writes.py:McpWriteTests.test_several_full_credentials_are_named`
- `tests/test_sync_jobs.py:SyncJobStoreTests.test_a_cancelled_running_job_fails_when_it_returns_to_the_queue`
- `tests/test_sync_jobs.py:SyncJobStoreTests.test_cancel_fails_only_jobs_that_have_not_started`

### Requirement: MD15 Snapshots and visibility
The system SHALL snapshot the rows each bulk or named removing call of a full credential changes, and SHALL push bulk calls with their counts as `mcp_action` without a switch.

#### Scenario: Undo snapshot
- **WHEN** a full credential's bulk call or named delete commits
- **THEN** the rows it changed (as they were, and the digest of what it left) are kept under `mcp_snapshot:<turn>` with the receipt keeping only that reference and its sha256; a failed store refuses the call with nothing written; snapshots stay 30 days and the newest 3 always, and the local data purge deletes them with the key/value table

#### Scenario: Undo from the snapshot
- **WHEN** the athlete undoes an MCP turn with snapshotted calls
- **THEN** the rows are restored newest call first, all-or-nothing, from the snapshot alone and never also from that call's change history, and the undo refuses when a row changed since the call

#### Scenario: A bulk call's own turn
- **WHEN** a full credential's bulk or named removing call runs while an MCP turn is open, or another write follows it
- **THEN** the call opens and closes its own MCP turn, so a later untracked write never makes its snapshot unreachable

#### Scenario: Visible afterwards
- **WHEN** a full credential's call is a step of an MCP turn
- **THEN** "Änderungen über MCP" lists, beyond the newest ten, the newest 50 undoable turns whose snapshot is still kept and counts the rest, and the card warns while a full credential exists and no device receives push

#### Scenario: Status of a queued job
- **WHEN** a `full` credential calls `get_sync_job`
- **THEN** it answers only for a job an MCP call queued (kept for a revoke, or a step of the open MCP turn), with its id, provider, type, status and progress, never its payload or provider text; any other job is refused with `sync_job_unknown`

#### Scenario: Refresh
- **WHEN** a full credential calls `start_provider_refresh`
- **THEN** it keeps its receipted step without a push and never runs a full resync

Evidence: `backend/coach/mcp_snapshots.py`, `backend/coach/mcp_writes.py`; `tests/test_mcp_writes.py`.

### Requirement: MD19 Full-scope deletes
The system SHALL let a `full` MCP credential use only the named removing (tool, action) pairs: meal and meal-template deletes (athlete decision 2026-12-01, #4432). Each runs in its own MCP turn after a snapshot of its rows. Every other removing spelling and body, skinfold and product deletes stay denied.

#### Scenario: A named delete
- **WHEN** a full credential calls one of the named removing pairs
- **THEN** it runs in its own turn after a snapshot, the removed rows are counted by kind from the snapshot diff in its transaction, and its receipt and an `mcp_action` push name the counts

#### Scenario: Restored as it was
- **WHEN** the athlete undoes an MCP delete turn of a meal or meal template
- **THEN** the snapshot restores the row; a single undo of that call's change-history entry fails without a write

Evidence: `backend/coach/write_gate.py:MCP_FULL_DELETES`, `backend/coach/mcp_snapshots.py`; `tests/test_mcp_writes.py`.

### Requirement: MD22 MCP is the only coaching path, and the app works without it
The app SHALL contain no model provider client, model selection or chat. Coaching runs only in the athlete's MCP client over the MCP endpoint. Every MCP tool that reads or writes athlete data SHALL have a UI path, or the athlete has dropped the function explicitly; the deterministic facts a read tool computes SHALL be visible in the UI.

#### Scenario: No in-app Coach
- **WHEN** the athlete opens the app
- **THEN** it opens on Ernährung (Tagebuch), the Ernährung header has a Mehr button that opens the Mehr menu, no screen offers a chat, a model choice, an API key field or a "Mit Coach besprechen" button, and `/api/chat/*` and `/api/coach/*` answer 404

#### Scenario: Parity is checked
- **WHEN** a tool spec with an MCP scope is added or changed
- **THEN** the parity test fails unless `docs/ui-coach-parity.md` names its UI place and an existing route; the values `MCP only` and `neither` are allowed only for the gaps the test lists (each with its issue), and a function the athlete dropped has neither a row nor a tool

#### Scenario: The context builder serves MCP
- **WHEN** an MCP client calls `read_coach_context`
- **THEN** the context comes from the same context service with the same source labels and untrusted-data marking as the UI's values

Evidence: `tests/test_api_routes_doc.py:ApiRoutesDocTests.test_ui_mcp_parity_matrix_names_every_tool_and_write_route`; `docs/ui-coach-parity.md`.
