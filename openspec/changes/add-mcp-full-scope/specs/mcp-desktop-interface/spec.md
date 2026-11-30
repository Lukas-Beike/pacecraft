## ADDED Requirements

### Requirement: MD14 Full-access MCP credential
The system SHALL offer a third MCP credential scope `full` ("Vollzugriff", athlete decision 2026-11-30, #4402): created with `APP_PASSWORD`, `confirm_full: true` and one bound client address, at most one at a time, expiring after 30 idle days, never upgraded in place, and checked against its bound socket peer at admission and again under the write lock.

#### Scenario: Creating a full credential
- **WHEN** the athlete creates a `full` credential with the app password, the confirmation and a client address
- **THEN** it is stored with scope `full` and the card shows the marked "Vollzugriff" chip; a create without `confirm_full` or the password, while another full credential exists, or with an address that is a default gateway, a trusted proxy, loopback or one of the server's own addresses fails with 400, 401 or 409 and stores nothing

#### Scenario: Bound to one client
- **WHEN** the full token is presented from a socket peer other than its bound /32 or /128 address
- **THEN** it is refused with the same 401 answer and failed-auth bucket as a bad token, before the refund and the last-used touch, the attempt is counted and notified, and nothing runs

#### Scenario: No upgrade in place, revoke cancels jobs
- **WHEN** a client or the UI tries to change a credential's scope, or the athlete revokes the full credential
- **THEN** no route changes a scope, and the revoke cancels its queued MCP-started jobs

#### Scenario: Full surface
- **WHEN** a `full` credential lists tools
- **THEN** it sees the `read_write` tools plus `stage_training_plan`, `commit_training_plan`, `replace_training_plan`, `apply_training_changes`, `preview_adaptive_replan`, `apply_adaptive_replan`, `start_intervals_plan_sync`, `sync_competitions`, `push_strength_to_garmin` and `start_provider_refresh`, and no delete, archive, connection check, conflict resolution, undo or web search tool

Evidence:
- unverified: implementation pending

### Requirement: MD15 Full-scope caps, bounded syncs and visibility
The system SHALL cap full-scope operations over a rolling 24 hours across credentials, reserved under the write lock before a call or its job runs and never refunded for a remote call: 3 bulk operations, 3 approvals, 4 remote syncs and 4 refreshes; SHALL bound every sync; SHALL store an undo snapshot before each bulk call; and SHALL send an always-on informational push while a full credential exists.

#### Scenario: Cap reached
- **WHEN** a full-scope call would exceed a rolling cap, counting every call whose impact contains bulk as a bulk operation and no job retry as a new write
- **THEN** it is denied before it runs with `cap_exceeded` and guidance naming the spent budget, the caps survive a restart, and a push and a diagnostics count record the hit

#### Scenario: Bounded sync
- **WHEN** a full-scope sync names `all_pending` or `repair`, reaches outside today to today+28 days, carries more than 14 remote deletions, or a Garmin removal names more than 7 or foreign or past workouts
- **THEN** it is refused with guidance naming the app; an allowed sync lists its created, changed and deleted counts in the receipt and the push

#### Scenario: Undo snapshot
- **WHEN** a full-scope bulk call runs
- **THEN** a snapshot of the plan units and plans it may touch is stored first under `mcp_snapshot:<turn>` (the receipt keeps its reference and sha256, at most 2 MiB per call and 4 MiB per turn, kept 30 days with the newest 3), a call over the limit or with a failed store is refused before any write, and its undo restores all-or-nothing, refusing when a unit's revision changed since

#### Scenario: Visible afterwards
- **WHEN** a full-scope call commits
- **THEN** its receipt is in "Änderungen über MCP" marked "Vollzugriff", a remote sync, approval or bulk call sends an `mcp_action` push, the card warns when no push subscription exists, and a remote sync is not reversed by undo

#### Scenario: Conditions in the docs
- **WHEN** the athlete reads the setup docs
- **THEN** a full credential is tied to a client pinned by digest without automatic updates, with a fixed IP, no Docker socket or host mounts, an egress allowlist and two-factor login on the Claude account, with the macvlan fixed IPv4 and host-access note

Evidence:
- unverified: implementation pending
