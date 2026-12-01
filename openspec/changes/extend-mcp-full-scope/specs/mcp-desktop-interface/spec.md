## ADDED Requirements

### Requirement: MD19 Full-scope deletes and archives
The system SHALL let a `full` MCP credential use only the named removing (tool, action) pairs: plan-unit delete changes, library archive, plan archive, meal, meal-template and competition deletes (athlete decision 2026-12-01, #4432). Each call runs in its own MCP turn after a snapshot of its rows, with no daily cap. Every other removing spelling and body, skinfold, feedback, zone and session deletes stay denied.

#### Scenario: A named delete
- **WHEN** a full credential calls one of the named removing pairs
- **THEN** it runs in its own turn after a snapshot, the removed rows are counted from the snapshot diff in its transaction, and its receipt and push name the counts

#### Scenario: Restored, never deleted remotely
- **WHEN** the athlete undoes an MCP delete turn of a competition, unit or template
- **THEN** the snapshot restores the row and its remote links and removes its tombstone and label, so a later sync does not delete it remotely; after a sync already deleted it, the row returns unlinked and pending and the next sync re-creates it

#### Scenario: Other spellings
- **WHEN** an MCP call uses any other removing spelling (a hard plan delete, a template delete, an alias, forget, cleanup, replace)
- **THEN** it is denied for every scope

Evidence:
- unverified: implementation pending

### Requirement: MD20 Full-scope illness actions
The system SHALL let a `full` MCP credential override an illness block, end or shorten a reported illness in a check-in, and end an approved pause or approve the illness-return stage in a replan apply only when `illness_action` matches the effect the server derives from the stored before and after state (#4432). All illness actions share a cap of 3 per rolling 24 hours, and each is pushed with its action and dates.

#### Scenario: Matching action
- **WHEN** a full call carries the `illness_action` that matches its derived effect within the cap
- **THEN** the action runs for that call only, an `mcp_action` push names it and its dates, its change history carries `mcp:<id>`, and the receipt notes an affected synced pause

#### Scenario: Missing, mismatched or no effect
- **WHEN** the argument is missing, does not match the derived effect, has no illness effect, passes the cap, or comes from `read_write`
- **THEN** the call is refused and rolled back (`illness_action_mismatch`, or the unchanged `illness_hard`, `illness_clear_denied`, `illness_return_denied`)

Evidence:
- unverified: implementation pending

### Requirement: MD21 Full-scope syncs without the window
The system SHALL run a `full` credential's plan sync, competition sync, Garmin push and illness sync to Intervals.icu without the today-to-28-days window (#4432). It keeps the `created` or `selected` scopes, 14 Intervals.icu deletions and 7 Garmin removals per sync with server-added leftovers carried nearest first, the complete competition manifest refused while a competition is in conflict, the 4 remote syncs per 24 hours, and the counts in receipt and push.

#### Scenario: Far-future sync
- **WHEN** a full credential syncs units, races or an illness pause months ahead within the limits
- **THEN** the sync runs, and its receipt and push name the created, changed, deleted and left-for-app counts and how many deletions come from MCP deletes

#### Scenario: Limits and conflicts
- **WHEN** a full sync names more deletions than its limit, uses `all_pending` or `repair`, removes a Garmin workout this app did not send, or syncs competitions while one is in `conflict`
- **THEN** it is refused before a job is queued

Evidence:
- unverified: implementation pending
