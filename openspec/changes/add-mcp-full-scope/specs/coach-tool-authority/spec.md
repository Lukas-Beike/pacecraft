## ADDED Requirements

### Requirement: CA21 MCP full authority
The system SHALL decide a `full` MCP credential's calls with an authority marked `mcp_origin` and `mcp_full`, never `athlete_started` and without classifier (athlete decision 2026-11-30, #4402): it confirms planning bulk and whole-plan impact, the approval of the latest named preview, the Intervals.icu sync and Garmin send/remove, and never a delete, an archive or the illness override; every other check still applies.

#### Scenario: Whole plan
- **WHEN** a full-scope call commits or replaces a whole plan or changes more than 7 planning records within its caps
- **THEN** `check_write` admits it and the plan guard, scope, object and period checks still apply; the superseded plan of a replace is archived as part of that replace, tracked and undoable

#### Scenario: Delete or archive
- **WHEN** a full-scope call deletes or archives records in any domain, or archives a plan on its own
- **THEN** it is denied with `impact_not_confirmed` and nothing is written

#### Scenario: Approval
- **WHEN** a full-scope `apply_adaptive_replan` names the latest stored preview, at most 30 minutes old and not yet applied, with `approved: true`
- **THEN** it applies that preview once; any other preview, an older or applied one, or a call without `approved` is denied without effect

#### Scenario: Illness block
- **WHEN** a full-scope plan write produces a blocking `illness_hard` finding
- **THEN** it is refused with guidance naming the app; no MCP scope overrides it (epic #4403)

#### Scenario: Guards keyed on the athlete
- **WHEN** a guard decides by `athlete_started` (connection check, full resync)
- **THEN** a full-scope call is denied by it

Evidence:
- unverified: implementation pending the security review of this design
