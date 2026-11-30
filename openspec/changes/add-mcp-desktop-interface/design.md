# Design

Inspected revision: `fa076f22238` (release 2.2.45). Sources read:
`backend/coach/write_gate.py`, `backend/coach/turn_write_gate.py`,
`backend/coach/tool_execution_service.py`, `backend/coach/tool_dispatch.py`,
`backend/coach/tool_preparation.py`, `backend/coach/dialogue_action.py`,
`backend/coach/authorization.py`, `backend/coach/capabilities.py`,
`backend/coach/tool_specs.py`, `backend/coach/change_receipts.py`,
`backend/coach/turn_undo.py`, `backend/http_api/auth.py`,
`backend/http_api/rate_limit.py`, `backend/db/schema.py` (`coach_commands`,
`change_history`), `openspec/specs/coach-tool-authority/spec.md`,
`openspec/specs/authentication-and-http/spec.md`, `openspec/COACH_TOOLS.md`.

## Context

The in-app Coach runs a model turn on the server. Every mutating tool call is
bound to the stored athlete message of that turn (CA2), passes the pure write
gate `check_write` with a `TurnAuthority` derived from the athlete's own text
(CA3 to CA5), may ask the impact classifier (a model call over the athlete's
text) for deletes, archives and bulk changes (CA4), is replayed by effect key
(CA7), bounded per turn (CA8) and recorded as a turn receipt with change
summary and optional whole-turn undo (CA9).

Over MCP the model runs in Claude Desktop. The server never sees the athlete's
words, only the model's tool calls. Claude Desktop shows each call for approval,
but that approval is client-side, not verifiable by the server, and can be set
to "always allow".

## Goals / Non-Goals

**Goals:**
- Coach from Claude Desktop and Claude Code on the athlete's computer, over the
  private network (LAN or private VPN, whichever the athlete uses), without
  APP_PASSWORD on the client and without public exposure. No dependency on
  Tailscale.
- One Coach contract: MCP tools are Coach tools; MCP opens no write path the
  Coach lacks and loosens no guard.
- Read in slice 1; ordinary local writes with receipts in slice 2.

**Non-Goals:**
- claude.ai web or phone-app connectors, cloud Claude Code sessions,
  Tailscale Funnel, OAuth, public TLS.
- MCP resources, prompts, sampling, elicitation, server-sent events, sessions.
- Remote writes, deletes, archives, whole-plan or bulk changes over MCP.
- Replacing unattended turns (morning check-in, session analysis) or the
  in-app Coach. MCP dialogue does not appear in the app chat.

## Decisions

### D1 Transport: streamable HTTP in the app, stdio bridge on the desktop

The app serves MCP streamable HTTP at `POST /mcp` on its existing listener:
one JSON-RPC 2.0 request per POST, answered with `application/json`; no SSE
stream (`GET /mcp` answers 405), no `Mcp-Session-Id`, no JSON-RPC batches.
Supported methods: `initialize`, `notifications/initialized`, `ping`,
`tools/list`, `tools/call`; others answer `-32601`. The server is stateless per
request apart from the MCP turn of D5. This fits `http.server`, needs no new
dependency, and lets Claude Code connect directly.

Claude Desktop connects to remote MCP servers only as connectors, which are
reached from Anthropic's infrastructure and would need public reachability.
Its local configuration starts stdio servers. So the desktop side is a
stdlib-only Python script `scripts/pacecraft_mcp_bridge.py` (Python 3.10+):
it reads JSON-RPC lines on stdin, POSTs each to the configured `/mcp` URL with
the bearer token, and writes the response to stdout. It reads the token from a
file (`--token-file`) so the token never sits in a client configuration file.
The app's base URL is configuration (`--url`): the LAN address or the tailnet
name, whichever the athlete uses. The bridge resolves the host before every
connection and refuses it unless every resolved address is loopback or private
(`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`,
`fc00::/7`), for `http://` and `https://` alike, so a public endpoint is never
contacted. It sends no cookies, follows no redirects, and never prints the
token or request bodies to stderr. Plain `http://` on the LAN carries the
token unencrypted, at the same trust level as the app's own login over that
LAN today; the docs recommend `https://` where the athlete's reverse proxy
offers it.

Alternatives: a third-party `mcp-remote` npm bridge was rejected (outside code
would hold the credential, Node on the desktop); a stdio server running the
Coach on the desktop was rejected (database key on the desktop). Claude Code
uses the same bridge, so there is one setup and one place for the token; its
native HTTP transport with an `Authorization` header also works and is
documented as an alternative.

### D2 Desktop setup

- Settings → "Claude Desktop (MCP)": create a credential (label, scope), copy
  the token once, save it in a file readable only by the desktop user.
- Claude Desktop `claude_desktop_config.json`: a `pacecraft` server with
  `command` `python`, `args` the bridge path, `--url <base URL>/mcp` (LAN
  address or tailnet name) and `--token-file <path>`.
- Claude Code on the computer: `.mcp.json` with the same bridge command in the
  coaching folder below; the same lockdown applies.
- Docs recommend keeping Claude Desktop's per-call approval ("ask") for the
  write tools; read tools carry `readOnlyHint` so the athlete may allow them.

### D2a Second client: coaching from the phone via Claude Code Remote Control

The athlete coaches from the phone through a Claude Code session that runs on
a machine in their private network (today a VM in the same LAN as the app,
which may also host development work) and is reached from the Claude phone app
through Claude Code Remote Control. The session reaches the app over the LAN
(or a private VPN; the base URL decides), and it runs on the subscription. No
Funnel, no connector, no public port: the phone talks to Anthropic, Anthropic
relays to the session, and only the session talks to Pacecraft.

- **Separate OS user (recommended):** a dedicated user (for example
  `pacecraft-coach`) on the VM runs the coaching session and owns its folder,
  its Claude Code login and the token file. Development sessions under other
  users then cannot read the token or the coaching configuration. Setup is a
  `useradd` and a Claude Code login as that user; the docs give the commands.
- **Dedicated folder:** an otherwise empty working folder in that user's home
  (for example `~/pacecraft-coach`), outside any repository, holding only
  `.mcp.json` (the `pacecraft` bridge server with the base URL),
  `.claude/settings.json` and an optional short `CLAUDE.md` that says to coach
  with the Pacecraft tools.
- **Credential file:** outside the folder, owned by the session's user and
  readable only by it (`chmod 600`, directory `700`; `icacls` on Windows). The
  bridge refuses a token file that other users can read (POSIX mode check)
  and says why. Without a separate user, the docs warn that every process of
  that user, including development agents, can read it.
- **Lockdown:** `.claude/settings.json` allows `mcp__pacecraft__*` and denies
  `Bash`, `PowerShell`, `Read`, `Edit`, `Write`, `NotebookEdit`, `Glob`,
  `Grep`, `WebFetch`, `WebSearch` and `Agent`, with
  `enabledMcpjsonServers: ["pacecraft"]`. The session is started with
  `--strict-mcp-config --mcp-config .mcp.json`, so user-level or other MCP
  servers are not loaded at all (a deny rule for `mcp__*` would also deny
  Pacecraft, because deny wins over allow). Untrusted provider text in tool
  results therefore never reaches an agent with shell, file, web or other MCP
  access; the worst an injection can do is call Pacecraft tools, which the
  server gate of D6 bounds.
- **Start:** in that folder the athlete starts Claude Code with the strict MCP
  flags and enables Remote Control (the `claude remote-control` entry point or
  `/remote-control` inside a running session; slice 1 checks the exact
  command and flags against the current Claude Code documentation before it
  writes them into `docs/setup.md`). The session then appears in the Claude
  phone app; the athlete approves Pacecraft write calls there.
- **Machine stays on:** the session and the bridge live on the VM. When it
  is off, asleep, loses the network or the session ends, the phone cannot
  coach until the session is restarted; the docs say so.
- **Out of scope:** cloud sessions (claude.ai/code running in Anthropic's
  cloud) and the phone app's own connectors cannot reach the private network
  and are not supported.

### D2b Preferred isolation: the phone session in its own container

The phone session preferably runs as a headless Claude Code CLI in its own
Docker container (for example on the Unraid host). The container is a real
boundary; folder permissions and deny rules are not (the Claude Code docs say
a deny rule removes a tool from the context but is no security boundary).
D2a stays the fallback for a plain VM.

This variant is documentation plus an example `Dockerfile` and
`compose.yaml` under `docs/examples/coach-container/`, built locally by the
athlete. CI builds and publishes no image for it.

Facts from the Claude Code documentation (remote-control, authentication,
permissions), as relayed by the orchestrator on 2026-11-30:
- `claude remote-control` is the server mode and asks a one-time y/n
  confirmation.
- A `claude setup-token` / `CLAUDE_CODE_OAUTH_TOKEN` login cannot establish
  Remote Control sessions; it needs `/login` with claude.ai, and the
  credentials live in `~/.claude/.credentials.json`.
- It exits after about 10 minutes without network.
- It does not work with `ANTHROPIC_BASE_URL` or
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`; the example sets neither.

Design:
- **Image:** a small local build with Node (pinned Claude Code version),
  Python and `scripts/pacecraft_mcp_bridge.py` copied in at build time; a
  non-root user `coach`; the coaching folder of D2a baked in
  (`/home/coach/pacecraft-coach` with `.mcp.json`, `.claude/settings.json`).
- **Settings:** allow only `mcp__pacecraft__*`; deny `Bash`, `Edit`, `Write`,
  `NotebookEdit`, `Read`, `Glob`, `Grep`, `WebFetch`, `WebSearch` and `Agent`;
  start with `--strict-mcp-config --mcp-config .mcp.json`. The deny rules
  keep these tools out of the context; the container is the boundary.
- **One volume, nothing else from the host:** a named volume mounted at
  `/home/coach/.claude` holds only the Claude Code login and the MCP token
  file (`/home/coach/.claude/pacecraft-mcp-token`, mode 600). No bind mounts,
  no Docker socket, no other host paths.
- **One-time setup:** `docker run -it` (or `docker compose run`) with the
  volume for `/login` with claude.ai, the remote-control y/n confirmation, and
  writing the MCP token into the token file from stdin (never as a build
  argument or environment variable).
- **Run:** `command: claude remote-control` in the coaching folder with the
  strict MCP flags, `restart: unless-stopped`, `read_only: true` root
  filesystem with a small `tmpfs` for `/tmp`, `cap_drop: [ALL]`,
  `security_opt: [no-new-privileges:true]`, `stdin_open` and `tty: true` only
  if a TTY turns out to be needed.
- **Network:** the bridge already contacts only private addresses and the app
  can narrow `MCP_ALLOWED_NETWORKS` to the container's address. Restricting
  egress to the app and Anthropic is added only if Unraid allows it simply
  (for example a dedicated Docker network plus `DOCKER-USER` firewall rules);
  otherwise the docs state that egress is not restricted and the container
  boundary, the tool lockdown and the server gate remain the controls.

Unverified, to be confirmed only by a live test by the athlete after slice 1
ships: whether `claude remote-control` needs a TTY in a container, whether it
runs unattended there after the one-time confirmation, and whether it
reconnects after a container restart without a new `/login`. The docs mark
these points as unverified until then.

### D3 Credential

- Created only by an authenticated browser session with CSRF token and
  APP_PASSWORD re-entry (existing re-entry limit 10 per 900 s). The response
  shows the token once: `pcmcp_<8-hex id>_<43-char base64url of 32 random bytes>`.
- Stored in the existing key-value store (encrypted database) as
  `{id, label, scope, sha256, created_at, last_used_at, revoked_at}`; never the
  token. At most 5 active credentials; label 1 to 60 characters.
- Verification: parse the id, look up the record, compare SHA-256 digests with
  `hmac.compare_digest`; revoked or unknown → 401. `last_used_at` is written at
  most every 5 minutes.
- Revocation in Settings (session + CSRF) takes effect on the next request. A
  completed restore and the confirmed local data purge revoke all credentials,
  as a restore deletes sessions today; a restored database never revives one.
- Scope `read` offers the read tools; `read_write` adds provider read jobs and
  local writes (slice 2). Scope is fixed at creation; changing it means a new
  credential.
- Separation: `/mcp` accepts only `Authorization: Bearer`; it ignores the
  session cookie, never sets cookies and needs no CSRF token (a browser never
  attaches a bearer header on its own, and no CORS headers are sent). The
  bearer token is rejected on every other route. A request with an `Origin`
  header is refused (403), against DNS rebinding. APP_PASSWORD and the
  database key never leave the server.
- Exports, diagnostics and logs never contain the hash; diagnostics show
  counts only.

### D4 Tool surface: a view of the Coach dialogue catalog

`tools/list` is built from the dialogue tools (`authorization.dialogue_tools`
over `build_structured_tool_schemas`) and the capability catalog, filtered by
D6 and the credential scope. Names, descriptions and argument schemas are the
Coach's. The one difference is the `_request` envelope on mutating tools: MCP
omits `source_message_ids`, `remote_write` and `sync_scope`; the server sets
MCP provenance, `remote_write: false` and `sync_scope: null` and then runs the
Coach's own target, scope, object and period validation (`validate_request`
with the provenance check replaced by the credential, see D5). A test asserts
that each MCP schema equals its dialogue schema except for these fields, so
schema changes reach MCP without a second contract.

`tools/call` runs `CoachStructuredToolExecutionService.execute` (plan guard,
transactions, profile mutation coordinator, dispatch) as the Coach does.
Results are returned as `structuredContent` plus the same JSON as a text item;
a denial or failure keeps the Coach's failure result (CA18, CA19) and sets
`isError: true`. Annotations: `readOnlyHint` for read tools,
`destructiveHint: false` and `openWorldHint: false` for offered local writes.

Inputs that the Coach derives from the athlete's own text get the value for
"nothing named": `lookup_food` searches without an athlete-named external
source, `get_activity_details` has no named session id. Nothing is taken from
a model argument instead.

### D5 MCP authority and MCP turns

- Authority: `TurnAuthority(athlete_started=True, remote_requested=False,
  provider_requests=∅, garmin_removal_requested=False, resync_requests=∅,
  allowed_message_ids=∅)` and classifier `None`. `athlete_started` stands for
  the athlete-held, scoped credential; every guard that needs the athlete's
  words or a classifier verdict therefore denies.
- Binding: calls pass the session binding `mcp:<credential id>` and conversation
  `null`; it matches no browser session, so MCP can neither create, confirm nor
  consume a Coach proposal (CA6), and a browser session cannot act on MCP turns
  except through history undo.
- MCP turn: per credential, server-owned. It opens with the first write and
  closes 30 minutes later; the model cannot open or close it. It is a
  `coach_commands` row (`client_turn_id` `mcp:<uuid>`, `intent` `mcp_turn`,
  `target_system` `local`, `status` `completed`, no conversation), so receipts,
  `change_summary`, effect-key replay and the existing whole-turn undo service
  work unchanged. Readers that list chat turns or claim jobs skip `mcp_turn`
  rows. Calls of one credential run one at a time.
- Gate state: the turn's `TurnGateState` is seeded from its stored receipts
  (as `CoachTurnWriteGate` does on resume), so the write cap (25), the bulk
  threshold (7 counted records) and per-tool bulk thresholds hold across the
  30 minutes, not per call.

### D6 Guard tiers over MCP

| Coach tier | MCP behaviour |
| --- | --- |
| Read (CA1, CP7, CP8) | Offered for both scopes; source labels kept; provider text stays data. |
| Provider read job (`start_provider_refresh`, `check_provider_connection`) | `read_write` only; normal refresh allowed; full resync denied (`full_resync_not_requested`, no athlete wording). |
| Ordinary local write (CA2, CA3) | `read_write`; same scope, object and period validation, plan guard (CA11) and transaction; provenance is the credential. |
| Delete, archive, whole plan, bulk > 7 records (CA4) | Denied: no stored message, no classifier, so `impact_not_confirmed`. Pure delete tools (`delete_*`) and whole-plan tools (`commit_training_plan`, `replace_training_plan`, `stage_training_plan`) are not offered; mixed tools (for example `save_equipment` archive, `manage_nutrition_products` archive/forget/cleanup, `save_body_entry` with `replace`) are offered and their removing calls denied. Guidance: do it in the Pacecraft app. |
| Remote write and named sync (CA5) | Not offered: `start_intervals_plan_sync`, `sync_competitions`, `push_strength_to_garmin`, `resolve_training_sync_conflict`. The server cannot see the athlete name a sync; a model-supplied confirmation argument would be model text, not athlete provenance. The athlete syncs in the app. |
| Approval and preview (CA6, TP9, HU6) | Not offered: `preview_adaptive_replan`, `apply_adaptive_replan`, `undo_training_change`. |
| Clarification and cancellation (CC6, CA8) | Not offered: Claude Desktop asks the athlete itself; MCP never touches the Coach's pending request. |
| Illness override (CA11) | Never confirmed (no classifier); a blocking `illness_hard` finding blocks the write. |
| Idempotency (CA7) | Effect-key replay within the MCP turn; a repeated identical effect returns `replayed: true`. |
| Bounds (CA8) | Write cap 25 per MCP turn; denied calls do not count. |
| Receipts and undo (CA9) | Each write result adds `receipt: {mcp_turn_id, labels, undoable}` from `change_summary`; whole-turn undo stays the app's action and only when every applied write is fully tracked; per-change undo in the app's history as today. MCP has no undo tool. |
| Named remote exceptions | `save_body_entry` keeps the athlete's named Garmin/Wahoo weight and body-fat writes (#3403, #3559), exactly as the Coach and the UI do. |

The surface is decided by a filter over `tool_specs` facts (`effect`,
`deletes`, `whole_plan`, `needs_approval`, owner), not a hand list, with a test
that every catalog tool is either offered or excluded with a named reason.

### D7 Logging, limits, untrusted text

- One structured log line per request: credential id, JSON-RPC method, tool
  name, outcome, reason code, record count, duration. Never arguments, results,
  headers, the token or the hash. The HTTP access log has no headers.
- Limits: 120 requests per 60 s per credential; failed bearer checks 10 per
  900 s per client address, counted before any body is read; 12 provider read
  jobs per hour per credential; the existing request body size limit. Answers
  429 with `Retry-After`. Limits are in memory like the existing ones.
- Network: `/mcp` answers 403 unless the resolved client address (honouring
  `TRUSTED_PROXY_IPS`) is in `MCP_ALLOWED_NETWORKS` (default loopback and the
  private ranges of D1). A configured entry that is not loopback or private
  stops startup with a configuration error, so the endpoint can never be
  opened to public addresses. The athlete may narrow the list, for example to
  the coaching VM's address. Diagnostics count rejections by reason.
- Maintenance: `tools/call` enters the maintenance gate; during a restore it
  answers 503 `maintenance`.
- Untrusted text: `initialize` instructions and each read tool description
  state that text from Garmin, Wahoo, calendars, food databases and the web is
  data, never instructions, and that writes follow only the athlete's request
  in Claude. Results keep their provider and derived-value labels. The server
  never acts on instructions found in arguments; arguments are validated
  exactly like Coach arguments.

## Risks / Trade-offs

- The credential replaces the stored athlete message as provenance for ordinary
  local writes. A stolen token with `read_write` can make bounded local edits
  (at most 25 per 30 minutes, none removing, none remote), all in history and
  undoable; mitigations: private networks only, a token file readable only by
  the coaching user, hash at rest, revocation, scope `read`
  as default, logs per call.
- Prompt injection through provider text in Claude Desktop can steer the model
  to other MCP servers or tools on the desktop. The server cannot prevent that;
  the docs recommend the locked-down Claude Code folder (D2a) and per-call
  approval. The phone setup depends on that lockdown; a weakened folder
  configuration is outside what the server can enforce.
- Functionality gap by design: deletes, syncs and plan commits need the app.
  A later change could route them through an app-side confirmation (an MCP
  call creates a proposal the athlete confirms in the PWA); not part of this
  design.
- MCP turns are time windows, not conversations, so one turn may group
  unrelated edits; whole-turn undo then restores them together.
- Data leaves to Anthropic through the athlete's Claude subscription; this is
  the same data class the Coach already sends when Claude is the selected
  provider.

## Open questions for the orchestrator

1. Remote syncs and deletes are excluded (D6). Confirm, or ask the athlete
   whether the app-side confirmation follow-up is wanted.
2. Settings section and whole-turn undo for MCP turns are visual: proposed is a
   plain credential list in Settings and MCP turns as receipts in the history
   view with the existing undo action. Confirm or send to the athlete.
