## ADDED Requirements

### Requirement: MD19 Full-scope deletes and archives
The system SHALL let a `full` MCP credential delete or archive plan units, library entries, plans, meals, meal templates and competitions (athlete decision 2026-12-01, #4432), each call in its own MCP turn after a snapshot of the rows it removes, capped at 10 deleted or archived records per rolling 24 hours, with counts in the receipt and an `mcp_action` push; body, skinfold, zone, session and feedback deletes stay denied.

#### Scenario: A named delete
- **WHEN** a full credential deletes a meal, a meal template or a competition, archives a library entry or a plan, or removes plan units within the cap
- **THEN** it runs in its own turn after a snapshot, its receipt and push name the counts, and its whole-turn undo restores the rows all-or-nothing

#### Scenario: Cap and excluded kinds
- **WHEN** a full call would pass 10 deleted or archived records in 24 hours, or deletes a body entry, skinfolds, zones, a session or feedback
- **THEN** it is denied before it runs and nothing is removed

Evidence:
- unverified: implementation pending

### Requirement: MD20 Full-scope illness actions
The system SHALL let a `full` MCP credential override a blocking illness finding, end or shorten a reported illness in a check-in, and end an approved illness pause or approve the illness-return stage in a replan apply only when the call names it in `illness_action` (#4432), capped at 3 per rolling 24 hours, always pushed and recorded with the MCP source.

#### Scenario: Named illness action
- **WHEN** a full call carries the matching `illness_action` within the cap
- **THEN** the action runs for that call only, an `mcp_action` push names it, and its change history carries `mcp:<id>`

#### Scenario: Unnamed or other scope
- **WHEN** a call would override, end or shorten an illness without `illness_action`, over the cap, or from a `read_write` credential
- **THEN** it is refused as today (`illness_hard`, `illness_clear_denied`, `illness_return_denied`)

Evidence:
- unverified: implementation pending

### Requirement: MD21 Full-scope syncs without the window
The system SHALL run a `full` credential's plan sync, competition sync and Garmin push without the today-to-28-days window (#4432), keeping the `created` or `selected` scopes, 14 Intervals.icu deletions and 7 Garmin removals per sync with server-added leftovers carried nearest first, the complete competition manifest, the 4 remote syncs per 24 hours and the counts in receipt and push.

#### Scenario: Far-future sync
- **WHEN** a full credential syncs units or races months ahead within the deletion limits
- **THEN** the sync runs and its receipt and push name the created, changed, deleted and left-for-app counts

#### Scenario: Limits stay
- **WHEN** a full sync names more deletions than its limit, uses `all_pending` or `repair`, or removes a Garmin workout this app did not send
- **THEN** it is refused before a job is queued

Evidence:
- unverified: implementation pending
