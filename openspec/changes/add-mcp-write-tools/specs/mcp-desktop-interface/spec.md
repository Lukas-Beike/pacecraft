# Spec Delta

## ADDED Requirements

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
- **WHEN** the MCP tool list is built for a `read_write` credential
- **THEN** Intervals.icu sync, Garmin push, sync-conflict resolution, adaptive replan preview and apply, undo preview, clarification, cancellation, delete, whole-plan and web-search tools are absent, and no Coach proposal can be created, confirmed or consumed over MCP

#### Scenario: Body entry over MCP
- **WHEN** an MCP call saves or changes an entered weight, body fat or skinfold measurement
- **THEN** it is saved locally only, with no Garmin or Wahoo write

Evidence:
- missing: added by this change (`backend/coach/write_gate.py`, the MCP write executor, tests)

### Requirement: MD5 One MCP turn, budgets, receipts and undo
The system SHALL group all MCP writes into one server-owned turn that opens with a write and closes after 30 minutes without one or when its whole-turn undo runs, stored as a `coach_commands` row with the Coach's 25 writes, 7 counted records, effect-key replay and change summary, plus a daily budget of 25 writes and 15 counted records.

#### Scenario: Receipt per write
- **WHEN** an MCP write commits
- **THEN** its result carries `receipt` with the MCP turn id, the change labels and `undoable`, and its change history rows carry the source `mcp:<credential id>`

#### Scenario: Budgets across credentials
- **WHEN** several credentials write, or writes continue after a turn closed
- **THEN** they share the one open turn and the daily budget, and a call over a budget is denied without effect

#### Scenario: Replay
- **WHEN** a call repeats an earlier successful effect of the turn
- **THEN** the stored result is returned with `replayed: true`

#### Scenario: Undo in the app closes the turn
- **WHEN** the athlete runs the whole-turn undo of an MCP turn from the MCP card
- **THEN** the changes are restored in one transaction or none, and the next MCP write opens a new turn

#### Scenario: Text written via MCP
- **WHEN** the change history or the Coach reads changes written via MCP
- **THEN** they are labelled "via MCP" with the credential's name, and the Coach's source policy treats their text as untrusted data

Evidence:
- missing: added by this change

### Requirement: MD12 MCP write surface and its limits
The system SHALL offer to `read_write` credentials the local write tools whose spec names the `read_write` MCP scope, `lookup_food` and `calculate_food_nutrition` within 30 calls per hour across all credentials, and a normal provider refresh within 12 jobs per hour; `read` credentials SHALL keep the read surface only.

#### Scenario: Scope split
- **WHEN** a `read` and a `read_write` credential list tools
- **THEN** only the `read_write` credential sees the write and external food tools, and a `read` credential's write call fails with `tool_scope_denied` without effect

#### Scenario: External food limit
- **WHEN** the 31st `lookup_food` or `calculate_food_nutrition` call arrives within an hour
- **THEN** it is refused as rate limited and nothing is looked up

Evidence:
- missing: added by this change

## MODIFIED Requirements

### Requirement: MD10 Planning, session analysis and nutrition over MCP
The system SHALL let an MCP client analyse sessions, read nutrition and read planning through the Coach's own read tools and playbooks, and let a `read_write` credential log and edit meals, give session feedback and create or edit single future plan units through the Coach's write tools and gate; week plans, whole-plan changes and deletes SHALL wait for the in-app confirmation stage.

#### Scenario: Session analysis
- **WHEN** a `read` credential analyses a completed session
- **THEN** `get_activity_details` returns the same laps, per-lap derivations, session report checks, comparable sessions, weather and planned units as for the in-app analysis, `read_coach_context` returns the thresholds in effect and recovery, and the `session_analysis` playbook for that sport is available

#### Scenario: Nutrition read
- **WHEN** a `read` credential reads nutrition
- **THEN** it gets the diary, saved products and templates, targets and the energy card, and no external food lookup is offered

#### Scenario: Planning read
- **WHEN** a `read` credential reads planning
- **THEN** it gets the planned units, the library, the training plans, the competitions, the profile and the planning brief

#### Scenario: Meal logging
- **WHEN** a `read_write` credential logs or edits a meal within the budgets
- **THEN** it may look up foods within 30 calls per hour, the entry is saved with its receipt, and a delete of an entry, template or product is denied

#### Scenario: Single future unit
- **WHEN** a `read_write` credential creates or edits one future unit within the budgets
- **THEN** the plan guard checks it and it is saved with its receipt

#### Scenario: Week plan
- **WHEN** an MCP client tries to write a week plan beyond 7 counted records or to commit or replace a whole plan
- **THEN** it is denied without effect, and the guidance names the app until the confirmation stage exists

Evidence:
- `backend/coach/mcp_surface.py:McpCoachSurface.call`
- `backend/coach/tool_specs.py:MCP_SCOPES`
- `tests/test_mcp.py:SurfaceTests.test_read_scope_lists_the_coach_schemas_plus_the_playbook_tool`
- missing: the write scenarios, added by this change
