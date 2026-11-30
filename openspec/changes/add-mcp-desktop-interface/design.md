# Design

Inspected revision: `fa076f22238` (release 2.2.45). Sources read:
`backend/coach/write_gate.py`, `backend/coach/turn_write_gate.py`,
`backend/coach/tool_execution_service.py`, `backend/coach/tool_dispatch.py`,
`backend/coach/tool_preparation.py`, `backend/coach/dialogue_action.py`,
`backend/coach/authorization.py`, `backend/coach/capabilities.py`,
`backend/coach/tool_specs.py`, `backend/coach/change_receipts.py`,
`backend/coach/turn_undo.py`, `backend/http_api/auth.py`,
`backend/http_api/rate_limit.py`, `backend/backup/restore_validation.py`,
`backend/nutrition/catalog.py`, `backend/db/schema.py` (`coach_commands`,
`change_history`), `openspec/specs/coach-tool-authority/spec.md`,
`openspec/specs/authentication-and-http/spec.md`, `openspec/COACH_TOOLS.md`.

Revised after the independent security review of 2026-11-30 (findings R1 to
R8 and improvements 9 to 12, folded in below) and the athlete's decision of
2026-11-30 on the confirmation stage.

## Context

The in-app Coach runs a model turn on the server. Every mutating tool call is
bound to the stored athlete message of that turn (CA2), passes the pure write
gate `check_write` with a `TurnAuthority` derived from the athlete's own text
(CA3 to CA5), may ask the impact classifier (a model call over the athlete's
text) for deletes, archives and bulk changes (CA4), is replayed by effect key
(CA7), bounded per turn (CA8) and recorded as a turn receipt with change
summary and optional whole-turn undo (CA9).

Over MCP the model runs in the athlete's MCP client (for example Claude
Desktop or Claude Code). The server never sees
the athlete's words, only the model's tool calls. The client shows each call
for approval, but that approval is client-side, not verifiable by the server,
and can be set to "always allow".

## Goals / Non-Goals

**Goals:**
- Coach from any MCP client (tested: Claude Desktop, Claude Code) over the
  private network (LAN or
  private VPN, whichever the athlete uses), without APP_PASSWORD on the client
  and without public exposure. No dependency on Tailscale.
- One Coach contract: MCP tools are Coach tools; MCP opens no write path the
  Coach lacks and loosens no guard.
- Serve the athlete's three goals (orchestrator, 2026-11-30): planning,
  session analysis and nutrition, with the Coach's own coaching knowledge
  (D9) and the slice split of D10.
- Read and coaching knowledge in slice 1; ordinary local writes with receipts
  in slice 2; the in-app confirmation stage, plan approval first, right after.

**Non-Goals:**
- claude.ai web or phone-app connectors, cloud Claude Code sessions,
  Tailscale Funnel, OAuth, public TLS.
- MCP resources, sampling, elicitation, server-sent events, sessions (MCP
  prompts are used only for the static coaching knowledge of D9).
- Deletes, archives, whole-plan or bulk changes, remote writes and provider
  pushes over MCP in slices 1 and 2 (see the follow-up stage).
- Replacing unattended turns (morning check-in, session analysis) or the
  in-app Coach. MCP dialogue does not appear in the app chat.

## Decisions

### D1 Transport: MCP revision 2026-07-28 in the app, stdio bridge on the client

Any MCP client may connect (athlete, 2026-11-30): the interface is generic MCP,
and Claude Desktop, Claude Code and the container are tested examples, not the
contract. Security never relies on a client's own per-call approval; only the
server's guards decide what a call may do.

The app implements MCP revision **2026-07-28** over Streamable HTTP at
`POST /mcp` on its existing listener (checked against the specification text
on 2026-11-30):

- **Stateless:** no `initialize` handshake, no protocol session and no
  `Mcp-Session-Id`. Every request carries `params._meta` with
  `io.modelcontextprotocol/protocolVersion` and
  `io.modelcontextprotocol/clientCapabilities`; a missing field answers HTTP
  400 with `-32602`, an unsupported version HTTP 400 with `-32022` and
  `data.supported`. The 30-minute MCP turn of D5 is app state keyed by the
  credential, not a protocol session.
- **Standard headers:** `MCP-Protocol-Version` must equal the `_meta` version,
  `Mcp-Method` the method, and `Mcp-Name` the `name` or `uri` of `tools/call`,
  `prompts/get` and `resources/read` (Base64-wrapped values `=?base64?…?=` are
  decoded); a missing or different header answers HTTP 400 with `-32020`.
- **Methods:** `server/discover` (supported versions, capabilities with
  `tools`, `prompts`, `resources` and the extension
  `io.modelcontextprotocol/skills`, instructions), `tools/list`, `tools/call`,
  `prompts/list`, `prompts/get`, `resources/list`, `resources/read`,
  `skills/list`, `skills/get` (D9). Every result has `resultType: "complete"`
  and `_meta["io.modelcontextprotocol/serverInfo"]`; list and read results
  carry `ttlMs` and `cacheScope: "private"`. An unknown method answers HTTP 404
  with `-32601`; a missing prompt, resource or skill `-32602`.
- **Shape:** one JSON-RPC request or notification per POST, answered with
  `application/json` (never an event stream); a notification answers 202
  without a body; `GET /mcp` answers 405. `subscriptions/listen` is not
  offered, so lists carry no change notifications.
- **Dual era:** a client of revision 2025-11-25 or 2025-06-18 that sends
  `initialize` without the `_meta` version is served the legacy way (the
  specification allows a dual-era server); every other rule of this design
  applies to it unchanged.
- **Authorization:** the specification makes authorization optional for HTTP
  and describes OAuth 2.1; Pacecraft uses its own static bearer credential
  (D3), valid only for this server, answering 401 for an invalid one. OAuth
  would need an authorization server, which this single-athlete LAN app does
  not have.

Clients that only start local programs (stdio), such as Claude Desktop, use a
stdlib-only Python script `scripts/pacecraft_mcp_bridge.py` (Python 3.10+):
it reads JSON-RPC lines on stdin, POSTs each to `<base URL>/mcp` with the
bearer token and the standard headers derived from the message, and writes
the response to stdout (a JSON-RPC error body of any status is forwarded).

- The base URL is configuration (`--url`): the LAN address or the tailnet
  name, whichever the athlete uses.
- The bridge resolves the host before every connection and refuses it unless
  every resolved address is loopback or private (`10.0.0.0/8`,
  `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `fc00::/7`), then
  connects to the vetted address, so a public endpoint is never contacted.
- Plain `http://` is accepted only with an IP literal; a hostname requires
  `https://` with certificate verification, so a spoofed DNS answer cannot
  obtain the token (improvement 10). On `http://` the token crosses the LAN
  unencrypted, at the trust level of the app's own login over that LAN; the
  docs say so.
- The token comes from a file (`--token-file`), never from a configuration
  file, argument or environment variable. On POSIX the bridge refuses a token
  file with group or other permission bits and says why, without reading it.
- It sends no cookies, follows no redirects, never injects a header value with
  CR or LF, and never prints the token or bodies to stderr.

Alternatives: a third-party `mcp-remote` npm bridge was rejected (outside code
would hold the credential); a stdio server running the Coach on the client
was rejected (database key on the client). A client that speaks Streamable
HTTP with a fixed bearer header connects without the bridge.

### D2 Client setups

Common to every setup: the docs recommend a `read` credential unless the
athlete wants local writes from that client; read tools carry
`readOnlyHint`. A client's per-call approval is a convenience, never a control.

- **Generic client:** Streamable HTTP to `<base URL>/mcp` with
  `Authorization: Bearer <token>`, or the bridge for stdio-only clients.
- **Claude Desktop** (tested example): `claude_desktop_config.json` with a
  `pacecraft` server, `command` `python`, `args` the bridge path, `--url` and
  `--token-file`.
- **Claude Code** (tested example): `.mcp.json` with the same bridge command
  in a dedicated coaching folder with the lockdown of D2a.
### D2a Phone coaching: a Claude Code session in a dedicated folder (fallback)

The athlete coaches from the phone through a Claude Code session on a machine
in their private network (today a VM in the same LAN as the app, which may
also host development work), reached from the Claude phone app through Claude
Code Remote Control. The session reaches the app over the LAN or a private VPN
(the base URL decides) and runs on the subscription. The phone talks to
Anthropic, Anthropic relays to the session, and only the session talks to
Pacecraft. This variant is the fallback; D2b is preferred.

- **Separate OS user (recommended):** a dedicated user (for example
  `pacecraft-coach`) runs the session and owns its folder, its Claude Code
  login and the token file; development sessions under other users cannot read
  them. Setup is a `useradd` and a Claude Code login as that user.
- **Dedicated folder:** an otherwise empty folder in that user's home, outside
  any repository, holding only `.mcp.json`, `.claude/settings.json` and an
  optional short `CLAUDE.md`.
- **Token file:** outside the folder, mode 600 in a 700 directory, owned by
  that user. Without a separate user the docs warn that every process of that
  user, including development agents, can read it.
- **Lockdown (R8):** an allow-only tool configuration: the session's built-in
  tool set is restricted to none (the CLI's tool restriction option, checked
  against the current Claude Code documentation in slice 1), `allow` holds
  only `mcp__pacecraft__*`, and `deny` holds `Bash`, `PowerShell`, `Edit`,
  `Write`, `NotebookEdit`, `Read`, `Glob`, `Grep`, `WebFetch`, `WebSearch`,
  `Agent` and explicit `Read(<token path>)`, `Glob(<token directory>)` and
  `Grep(<token directory>)` rules. The session starts with
  `--strict-mcp-config --mcp-config .mcp.json`, so no other MCP server loads
  (a deny on `mcp__*` would also deny Pacecraft). Deny rules keep tools out of
  the context but are no security boundary; the OS user is the boundary here.
- **Start:** Claude Code in that folder with the strict MCP flags, then Remote
  Control (`claude remote-control`, or `/remote-control` in a session; slice 1
  checks the exact command against the current documentation).
- **Machine stays on:** when the machine is off or asleep, loses the network or
  the session ends, phone coaching stops until the session is restarted.
- **Out of scope:** cloud sessions (claude.ai/code in Anthropic's cloud) and
  the phone app's connectors cannot reach the private network.

### D2b Phone coaching in its own container (preferred)

The phone session preferably runs as a headless Claude Code CLI in its own
Docker container (for example on the Unraid host). The container is the
boundary; folder permissions and deny rules are not. This variant is
documentation plus an example `Dockerfile` and `compose.yaml` under
`docs/examples/coach-container/`, built locally by the athlete; CI builds and
publishes no image.

Facts from the Claude Code documentation (remote-control, authentication,
permissions), as relayed by the orchestrator on 2026-11-30: `claude
remote-control` is the server mode and asks a one-time y/n confirmation; a
`claude setup-token` / `CLAUDE_CODE_OAUTH_TOKEN` login cannot establish Remote
Control sessions, which need `/login` with claude.ai (credentials in
`~/.claude/.credentials.json`); it exits after about 10 minutes without
network; it does not work with `ANTHROPIC_BASE_URL` or
`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`, and the example sets neither.

- **Image:** a local build with Node (pinned Claude Code version), Python and
  the bridge copied in at build time; non-root user `coach`; the coaching
  folder of D2a baked in with the same allow-only lockdown.
- **One volume, no host mounts:** a named volume at `/home/coach/.claude`
  holds only the Claude Code login and the MCP token file (mode 600). No bind
  mounts, no Docker socket, no other host paths.
- **One-time setup:** `docker run -it` with the volume for `/login`, the
  remote-control confirmation, and writing the token into the token file from
  stdin (never a build argument or environment variable).
- **Run:** `claude remote-control` with the strict MCP flags,
  `restart: unless-stopped`, read-only root filesystem with a `tmpfs` for
  `/tmp`, `cap_drop: [ALL]`, `no-new-privileges`; `tty: true` only if a TTY
  turns out to be needed.
- **Network:** egress restricted to the app and Anthropic where Unraid allows
  it simply (a dedicated Docker network plus `DOCKER-USER` rules); otherwise
  the docs say egress is open. The container's own address is what the app
  allowlists (D7).
- **Unverified** until a live test by the athlete after slice 1 ships: whether
  Remote Control needs a TTY in a container, runs unattended after the
  one-time confirmation, and reconnects after a restart without a new
  `/login`.

### D3 Credential

- **Creation:** only by an authenticated browser session with CSRF token and
  APP_PASSWORD re-entry (existing re-entry limit 10 per 900 s). The response
  shows the token once (`pcmcp_<8-hex id>_<43-char base64url of 32 random
  bytes>`) and carries `Cache-Control: no-store` (R6).
- **Storage:** the existing key-value store (encrypted database) holds
  `{id, label, scope, digest, check, created_at, last_used_at}` and never the
  token. `digest` is HMAC-SHA256 of the token under a key derived from
  APP_PASSWORD (`HMAC(APP_PASSWORD, "pacecraft-mcp-credential-v1")`, held only
  in memory); `check` is the same HMAC over the id. At most 5 credentials;
  label 1 to 60 characters.
- **Verification (improvement 11):** parse the token, compute its HMAC, then
  compare with `hmac.compare_digest` against the record's digest, or against
  a fixed dummy digest when the id is unknown or the format is malformed, so
  unknown id, wrong secret and expired credential take the same path and give
  the same 401. `last_used_at` is written at most every 5 minutes.
- **Expiry:** a credential unused for 90 days is deleted on the next check or
  at startup.
- **Revocation (R5):**
  - In Settings (session + CSRF), effective on the next request.
  - Restore: the credential records are deleted inside the restored database
    in the same transaction that deletes its sessions
    (`backend/backup/restore_validation.py`, before the commit), so no crash
    window can leave a restored credential behind.
  - APP_PASSWORD change: the digest key derives from APP_PASSWORD, so no
    stored digest matches after a change; at startup, records whose `check`
    does not match the current key are deleted.
  - The confirmed local data purge deletes them.
- **Scopes:** `read` offers the read tools without external calls (D4);
  `read_write` adds provider refresh, the external food tools under a limit
  and local writes (slice 2). Scope is fixed at creation.
- **Separation:** `/mcp` accepts only `Authorization: Bearer`; it ignores the
  session cookie, never sets cookies and needs no CSRF token (a browser never
  attaches a bearer header on its own, and no CORS headers are sent). The
  bearer token is rejected on every other route. A request with an `Origin`
  header is refused (403), against DNS rebinding. APP_PASSWORD and the
  database key never leave the server.
- **Exposure (R6):** the token stays out of the PWA device snapshot, the
  service-worker cache, the state events and diagnostics bodies; the create
  response is not cached by the service worker. The credential records stay
  out of every settings read and every export: settings reads and exports use
  an allowlist of keys, and a test asserts the MCP key is not in it. The
  Settings list shows id, label, scope, created and last used, never digests.
  Diagnostics show counts only.
- **Endpoint off until used (R4):** `/mcp` answers 404 while no credential
  exists or `MCP_ALLOWED_NETWORKS` is empty.

### D4 Tool surface: an explicit allowlist over the Coach dialogue catalog

- **Allowlist (R7):** each `ToolSpec` gains an `mcp` field
  (`"read"`, `"read_write"` or absent). Absent means excluded, so a new or
  unknown tool is never offered over MCP until its tier is reviewed; a test
  asserts the default and that every offered tool satisfies the D6 rules (no
  delete, whole-plan, approval, remote or control effect; no tool outside the
  dialogue catalog).
- **Schemas:** names, descriptions and argument schemas are the Coach's
  dialogue schemas. The one difference is the `_request` envelope on mutating
  tools: MCP omits `source_message_ids`, `remote_write` and `sync_scope`; the
  server sets MCP provenance, `remote_write: false` and `sync_scope: null` and
  then runs the Coach's own target, scope, object and period validation. A
  test asserts each MCP schema equals its dialogue schema except these fields.
- **Execution:** `tools/call` runs `CoachStructuredToolExecutionService.execute`
  (plan guard, transactions, profile mutation coordinator, dispatch). Results
  are `structuredContent` plus the same JSON as a text item; a denial or
  failure keeps the Coach's failure result (CA18, CA19) with `isError: true`.
  Annotations: `readOnlyHint` for read tools, `destructiveHint: false` for
  offered local writes.
- **External food tools (R2):** the `EXTERNAL_FOOD_LOOKUP_TOOLS`
  (`lookup_food`, `calculate_food_nutrition`, `search_web_for_product_values`)
  send model-chosen strings to external services, and
  `search_web_for_product_values` runs a paid web search and stores the values
  (`backend/nutrition/catalog.py`, `_remember_web_values`). Decision: none of
  them is in `read`. Under `read_write`, `lookup_food` and
  `calculate_food_nutrition` are offered with a shared limit of 30 calls per
  hour across all credentials; `search_web_for_product_values` is not offered
  (paid, and it writes without a receipt).
- **Athlete-named inputs:** inputs the Coach derives from the athlete's own
  text get the value for "nothing named": `lookup_food` uses no athlete-named
  external source, `get_activity_details` has no named session id. Nothing is
  taken from a model argument instead.

### D5 MCP authority and the MCP turn

- **Authority (R7):** `TurnAuthority` gains an explicit origin marker,
  `mcp_origin: bool`. The MCP authority is
  `TurnAuthority(athlete_started=False, mcp_origin=True, remote_requested=False,
  provider_requests=∅, garmin_removal_requested=False, resync_requests=∅,
  allowed_message_ids=∅)` with classifier `None`. `check_write` admits an MCP
  call only for an offered local write whose impact is empty (no delete, no
  bulk) and within the MCP budgets; every other guard keyed on
  `athlete_started` (connection check, full resync, illness override,
  approvals) stays closed, so a guard that forgets MCP fails closed.
- **Binding:** calls pass the session binding `mcp:<credential id>` and
  conversation `null`; it matches no browser session, so MCP can neither
  create, confirm nor consume a Coach proposal (CA6).
- **One MCP turn (R1):** one turn for all credentials, server-owned. It opens
  with the first MCP write and stays open while writes follow; it closes after
  30 minutes without an MCP write, or when the athlete runs its whole-turn
  undo in the app. A new turn opens only after it closed; the model cannot
  open or close one. It is a `coach_commands` row (`client_turn_id`
  `mcp:<uuid>`, `intent` `mcp_turn`, `target_system` `local`, `status`
  `completed`, no conversation), so receipts, `change_summary`, effect-key
  replay and the existing whole-turn undo service work unchanged. Readers that
  list chat turns or claim jobs skip `mcp_turn` rows. All MCP tool calls run
  one at a time under one lock.
- **Budgets (R1):** inside a turn the Coach's bounds hold: 25 allowed writes,
  7 counted records (CA4 bulk threshold) and per-tool bulk thresholds, seeded
  from the turn's stored receipts. Across turns a daily budget per
  athlete-local day applies to all MCP writes together: 25 allowed writes and
  15 counted records. A call over a budget is denied without effect
  (`cap_exceeded` or `impact_not_confirmed`); denied calls do not count.
- **Origin tag (improvement 9):** MCP writes record `mcp` as the
  `change_history` source. When records last written by MCP enter the in-app
  Coach context, their free text is labelled "via MCP" plus the credential's
  name (for example "via MCP (Handy)") and treated as untrusted data, like
  provider text (CP8). The history view shows the same label.

### D6 Guard tiers over MCP

| Coach tier | MCP behaviour |
| --- | --- |
| Read (CA1, CP7, CP8) | Local read tools offered for both scopes; source labels kept; provider text stays data. |
| External food lookups | Not in `read`. `read_write`: `lookup_food`, `calculate_food_nutrition` with 30 calls per hour; `search_web_for_product_values` not offered. |
| Provider read job | `read_write`: `start_provider_refresh` (normal refresh) allowed, full resync denied (`full_resync_not_requested`); `check_provider_connection` not offered (needs an athlete-started turn). |
| Ordinary local write (CA2, CA3) | `read_write`; same scope, object and period validation, plan guard (CA11) and transaction; provenance is the credential; MCP turn and daily budgets apply. |
| Delete, archive, whole plan, bulk (CA4) | Denied (`impact_not_confirmed`): no stored message, no classifier. Pure delete and whole-plan tools (`delete_*`, `commit_training_plan`, `replace_training_plan`, `stage_training_plan`) are not offered; removing calls of mixed tools (`save_equipment` archive, `manage_nutrition_products` archive/forget/cleanup, `save_body_entry`, `save_zones`, `save_skinfolds` with `replace`) are denied. Guidance: use the Pacecraft app. |
| Remote write and named sync (CA5) | Not offered: `start_intervals_plan_sync`, `sync_competitions`, `push_strength_to_garmin`, `resolve_training_sync_conflict`. |
| Provider push of body entries (R3) | `save_body_entry` and `save_skinfolds` over MCP save locally only; no Garmin or Wahoo write. The named exceptions #3403 and #3559 cover the athlete's own entry in the app or Coach, not an MCP client. The push comes with the follow-up confirmation stage. |
| Approval and preview (CA6, TP9, HU6) | Not offered: `preview_adaptive_replan`, `apply_adaptive_replan`, `undo_training_change`. |
| Clarification and cancellation (CC6, CA8) | Not offered; MCP never touches the Coach's pending request. |
| Illness override (CA11) | Never confirmed; a blocking `illness_hard` finding blocks the write. |
| Idempotency (CA7) | Effect-key replay within the MCP turn (`replayed: true`). |
| Receipts and undo (CA9) | Each write result adds `receipt: {mcp_turn_id, labels, undoable}`; whole-turn undo is an app action, offered only when every applied write is fully tracked, and closes the open turn; per-change undo in the app's history as today. MCP has no undo tool. |

### D7 Network, request shape, logging, limits

- **Supported topologies (R4):**
  1. Direct: the client connects to the app's listener and the socket peer is
     the client's own address (host networking, a LAN VM, or a container on a
     user-defined Docker network that reaches the app without NAT).
  2. One reverse proxy listed in `TRUSTED_PROXY_IPS` that sets
     `X-Forwarded-For`; the client address is resolved by the existing
     `resolve_client_ip` walk.
  Not supported: NAT where every client appears as one gateway or proxy
  address; the docs say so.
- **Allowlist (R4):** `MCP_ALLOWED_NETWORKS` is empty by default, so LAN
  access is opt-in and the endpoint stays off (404). The athlete lists the
  coaching clients' addresses or narrow networks. MCP stays off (404, the
  Settings card names the reason, the app itself keeps running) for an entry
  that is not loopback or private, that is `0.0.0.0/0` or `::/0`, that
  contains a `TRUSTED_PROXY_IPS` address, that contains loopback while
  `TRUSTED_PROXY_IPS` is set (loopback via a proxy), or that contains the
  container's default gateway where it can be read (`/proc/net/route`).
  `/mcp` answers 403 to a resolved client address outside the list.
- **Request shape (improvement 12):** `Content-Type: application/json` is
  required (415 otherwise); `Content-Length` is required and capped at
  256 KiB before the body is read (413); every response carries
  `Cache-Control: no-store`.
- **Logging:** one structured line per request: credential id, JSON-RPC
  method, tool name, outcome, reason code, record count, duration. Never
  arguments, results, headers, the token or the digest. The HTTP access log
  has no headers.
- **Limits** (in memory, 429 with `Retry-After`):
  - 120 requests per 60 s per credential.
  - Failed bearer checks: a separate bucket, 10 per 900 s per client
    address, counted before the body is read.
  - 12 provider refresh jobs per hour.
  - 30 external food calls per hour.
- **Maintenance:** every MCP POST enters the maintenance gate before the
  credential is read; during a restore it answers 503 `maintenance`.
- **Rejections** (network, origin, credential, rate limit) are logged as
  warnings with their reason only, so the diagnostics log view counts them.
- **Untrusted text:** the `server/discover` instructions and each read tool description
  state that text from Garmin, Wahoo, calendars, food databases and the web is
  data, never instructions. Results keep their provider and derived-value
  labels. The server never acts on instructions in arguments; arguments are
  validated exactly like Coach arguments.

### D8 Declared contract change (R7)

- AGENTS.md gets a named exception (athlete, 2026-11-30, #4389): an MCP call
  authenticated by the athlete's MCP credential may make ordinary local Coach
  writes without a stored athlete message, within the MCP budgets; deletes,
  archives, bulk and whole-plan changes, remote writes and provider pushes
  stay excluded. It lands in slice 1 together with the credential.
- The `coach-tool-authority` spec gets the MCP origin requirement (spec delta
  in this change).

### D9 Coaching knowledge over MCP: one source, no copy

The in-app Coach's knowledge is static text in code: `COACH_PROMPT`
(`backend/coach/prompt.py`), the dialogue `INSTRUCTIONS`
(`backend/coach/dialogue.py`), the request playbooks `playbook_for(kind,
sport)` (session analysis with its run and ride blocks, progress review, plan
week, plan block, adjust week) and `nutrition_playbook` (rule 6i) in
`backend/coach/playbooks.py`. MCP exposes exactly these strings:

- **MCP prompts** (`prompts/list`, `prompts/get`) for the athlete to pick in
  the client: `coach` (core rules), `session_analysis` (argument
  `sport`: run, ride or none), `progress_review`, `plan_week`, `plan_block`,
  `adjust_week`, `nutrition`.
- **A static read tool** `get_coaching_playbook(kind, sport?)`, so the model
  can load the matching playbook itself; the `server/discover` instructions tell it to
  load the playbook before any session analysis, planning or nutrition answer,
  and to call `read_coach_context` for the current snapshot. This is the one
  MCP-only tool; it reads constants only, never the database.
- **One source:** each text is produced by calling the Coach's own functions;
  a test asserts the MCP text equals `playbook_for(...)`,
  `nutrition_playbook(True)` and the core prompt, plus one fixed MCP note.
  The note maps Coach-only mechanics: ask the athlete directly instead of
  `clarify_coach_request`; tools not offered over MCP (`preview_adaptive_replan`,
  syncs, deletes) are done in the app; the `_request` envelope fields the
  server sets are omitted. The playbooks themselves are not copied or edited
  for MCP, so an analysis over MCP follows the same playbook as in the app.
- **No athlete data:** the texts are module constants; a test builds them
  without a database and asserts they contain no value from a seeded
  athlete fixture.
- **Skills (athlete, 2026-11-30):** the server declares the official Skills
  extension `io.modelcontextprotocol/skills` (SEP-2640) in `server/discover`
  together with `resources`, and implements `skills/list` and `skills/get`.
  Each skill is a directory served as `skill://<name>/<file>` resources
  (`resources/list`, `resources/read`, `text/markdown`); each entry lists
  every file with `sha256:` digest and byte size. First skills:
  `session-analysis` (SKILL.md from the session-analysis playbook, plus
  `run.md` and `ride.md` with the sport blocks), `week-planning` (plan-week
  playbook; propose in the chat, save or approve in the app until the
  confirmation stage), `meal-logging` (nutrition playbook) and
  `morning-checkin` (the Coach's morning check-in request
  `MORNING_MESSAGE`). Every skill also carries `coach-rules.md`, the core
  rules. SKILL.md is YAML frontmatter (`name`, `description`), one fixed
  skill note and the Coach text; the equality test covers every file.
  Skills are reference data, not higher-authority instructions, and change
  no guard. `get_coaching_playbook` and the prompts stay as the fallback for
  clients without the extension.

### D10 The three goals per slice

| Goal | Slice 1 (read) | Slice 2 (write) | Confirmation stage |
| --- | --- | --- | --- |
| Session analysis | `get_activity_details` (laps, per-lap derivations, `session_report` with every deterministic check, comparable sessions, weather, planned units), `get_training_report`, `list_recent_activities`, `read_coach_context` sections `current_performance` (thresholds in effect), `recovery`, `activities`; playbook `session_analysis` with the sport block. Parity by construction: the in-app analysis calls the same tools. | `save_activity_feedback`, `confirm_activity_session` within the budgets. No Coach tool stores an analysis text today, so MCP stores none. | none |
| Nutrition | `read_nutrition` (diary, saved products and templates, targets, `energy: true` for the energy card), `list_incomplete_nutrition_products`; nutrition playbook. | `save_nutrition_entry`, `update_nutrition_entry`, `log_nutrition_template`, `save_nutrition_template`, `save_nutrition_product`; `lookup_food` and `calculate_food_nutrition` with 30 calls per hour (R2), never under `read`. | deletes of entries, templates and products; product archive and cleanup |
| Planning | `list_planned_workouts`, `read_training_state`, `list_workout_library`, `list_training_plans`, `list_competitions`, `read_profile`, `read_coach_context` sections `planning_brief`, `calendar`, `daily_planning_context`; plan playbooks. | single future units: `apply_training_patch`, `apply_workout_library_plan`, `manage_training_templates` create/edit, `update_training_plan` non-archiving edits, `save_competition`; plan guard applies; at most 7 counted records per turn. | first: plan approval: Claude proposes a week, the athlete approves the preview in the app; then whole-plan commit/replace, deletes, syncs |

Slice 1 verifies each read row against the app's own screen (session report,
energy card, plan view) and lists any field the app shows that no read tool
returns as a gap in its PR, without adding a tool unless a Coach tool already
owns the data. The guards stay unchanged until the confirmation stage.

## Follow-up stage: confirmation in the app (athlete decision, 2026-11-30)

Deletes, archives, bulk changes, whole-plan commits and replacements, syncs,
and the Garmin/Wahoo push of MCP body entries (R3) come later through a
confirmation in the app: Claude only proposes, and the app shows a card or a
push notification that the athlete confirms in an authenticated session. It
comes right after slice 2, with plan approval first, because a week plan
usually exceeds the bulk limit and a whole-plan replace is CA4. It has its own
design and review; slices 1 and 2 contain none of it.

## Risks / Trade-offs

- The credential replaces the stored athlete message as provenance for
  ordinary local writes. A stolen `read_write` token can make at most 25
  local, non-removing writes over at most 15 records per day, with no remote
  write and no provider push; all are in history, tagged `mcp`, and
  undoable. Mitigations: opt-in private allowlist, a token file readable only
  by the coaching user, keyed digest at rest, expiry, revocation, `read` as
  the recommended scope, logs per call.
- Prompt injection through provider text can steer the client model to other
  tools on the client. The server cannot prevent that; the container variant
  (D2b) and the allow-only lockdown limit it, and the server gate bounds what
  Pacecraft tools can do.
- Functionality gap by design until the follow-up stage.
- One MCP turn may group unrelated edits; whole-turn undo restores them
  together.
- Data leaves to Anthropic through the athlete's Claude subscription; this is
  the same data class the Coach already sends when Claude is the selected
  provider.

## Pending before UI work

The Settings section for credentials and the MCP turn in the history view are
visual. Mockups in app style (the app's own CSS and components, rendered HTML)
go to the orchestrator for the athlete's choice before any UI is built; slice
1 ships the credential settings only after that choice.
