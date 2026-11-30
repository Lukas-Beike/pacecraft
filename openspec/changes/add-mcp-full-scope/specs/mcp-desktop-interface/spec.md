## ADDED Requirements

### Requirement: MD14 Full-access MCP credential
The system SHALL offer a third MCP credential scope `full` ("Vollzugriff", athlete decision 2026-11-30, #4402), created only with `APP_PASSWORD`, `confirm_full: true` and one bound client address, at most one at a time, expiring after 30 idle days and never upgraded in place; it SHALL add the whole-plan, adaptive, Intervals.icu, Garmin send/remove and normal refresh tools to the `read_write` surface, and no delete or archive.

#### Scenario: Creating a full credential
- **WHEN** the athlete creates a `full` credential with the app password and the confirmation
- **THEN** it is stored with scope `full`, the card shows it with the marked "Vollzugriff" chip, and a create without `confirm_full`, without the password or while another full credential exists fails with 400, 401 or 409 and stores nothing

#### Scenario: Bound to one client
- **WHEN** the full token is presented from a socket peer other than its bound /32 or /128 address
- **THEN** it is refused with the same 401 answer and failed-auth bucket as a bad token, and nothing runs

#### Scenario: No upgrade in place
- **WHEN** a client or the UI tries to change an existing credential's scope
- **THEN** no route does so; a wider scope needs a new credential

#### Scenario: Full surface
- **WHEN** a `full` credential lists tools
- **THEN** it sees the `read_write` tools plus `stage_training_plan`, `commit_training_plan`, `replace_training_plan`, `apply_training_changes`, `preview_adaptive_replan`, `apply_adaptive_replan`, `start_intervals_plan_sync`, `sync_competitions`, `push_strength_to_garmin` and `start_provider_refresh`, and no delete, archive, connection check, conflict resolution, undo preview or web search tool

#### Scenario: Full resync and Wahoo writes
- **WHEN** a `full` credential asks for a full resync or a Wahoo workout write
- **THEN** it is denied without effect, and a normal refresh runs within the sync cap

Evidence:
- unverified: implementation pending the security review of this design

### Requirement: MD15 Full-scope caps and visibility
The system SHALL cap full-scope operations per local day across credentials, persisted in `mcp_write_state`: 3 bulk or whole-plan operations, 3 approvals and 6 syncs and refreshes, besides the 25 writes; a bulk or whole-plan call SHALL first store an undo snapshot, every full-scope call SHALL be a receipted step of the MCP turn, and a remote sync or approval SHALL send an informational push.

#### Scenario: Cap reached
- **WHEN** a full-scope call would exceed one of its daily caps
- **THEN** it is denied before it runs with `cap_exceeded` and guidance naming the spent budget, and the caps survive a restart

#### Scenario: Undo snapshot
- **WHEN** a full-scope bulk or whole-plan call runs
- **THEN** a snapshot of the plan units and plans it may touch is stored in its transaction first, the whole-turn undo restores from it where tracked changes are incomplete, and a call whose snapshot cannot be stored is refused

#### Scenario: Visible afterwards
- **WHEN** a full-scope call commits
- **THEN** its receipt is in "Änderungen über MCP", marked "Vollzugriff", its whole-turn undo restores local changes as the Coach's does, and a remote sync is not reversed remotely

#### Scenario: Informational push
- **WHEN** a full-scope remote sync or approval runs
- **THEN** the athlete's devices get a push of type `mcp_action` naming the action, as information, not as a confirmation

#### Scenario: Trusted clients only
- **WHEN** the athlete reads the setup docs
- **THEN** they recommend "Vollzugriff" only for the athlete's own computer or a container pinned by digest, "Lesen" for third-party images, egress restricted where feasible and two-factor login on the Claude account

Evidence:
- unverified: implementation pending the security review of this design
