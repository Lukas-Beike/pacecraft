## ADDED Requirements

### Requirement: CA21 MCP full authority
The system SHALL decide a `full` MCP credential's calls with an authority marked `mcp_origin` and `mcp_full`, never `athlete_started` and without classifier (#4402), against an explicit allowlist checked inside `check_write`: bulk only for named planning tools, approval only for the named latest preview, remote only for the three sync tools; every tool not named is denied, `remote_write` is forced off elsewhere, and no delete, archive, illness override or illness clear is confirmed.

#### Scenario: Allowlist from the tool specs
- **WHEN** the deny matrix is generated from `TOOL_SPECS`
- **THEN** every tool is either allowed by name with its kinds or denied, a new tool is denied by default, and `resolve_training_sync_conflict`, `undo_training_change`, `check_provider_connection`, Wahoo workout writes and delete tools are denied

#### Scenario: Whole plan and the one archive
- **WHEN** a full-scope call commits or replaces a whole plan or changes more than 7 planning records within its caps
- **THEN** `check_write` admits it with the plan guard and every request check; a replace may archive exactly the one named, active superseded plan with an unchanged revision inside its snapshot, and every removing action or archived status alias in `apply_training_changes` and `update_training_plan` is denied

#### Scenario: Approval
- **WHEN** a full-scope `apply_adaptive_replan` names the latest stored preview, at most 30 minutes old and not yet applied, with `approved: true`
- **THEN** it applies that preview once, unless it would end an approved illness pause; any other preview or a call without `approved` is denied without effect

#### Scenario: Illness over MCP
- **WHEN** an MCP plan write produces a blocking `illness_hard` finding, or an MCP check-in would clear or shorten a reported illness
- **THEN** it is refused with guidance naming the app; a check-in may still set or extend an illness

#### Scenario: Remote flag
- **WHEN** a full-scope call to any tool but `start_intervals_plan_sync`, `sync_competitions` or `push_strength_to_garmin` carries `remote_write: true`
- **THEN** the server sets it to false before the Coach's preparation runs

Evidence:
- unverified: implementation pending
