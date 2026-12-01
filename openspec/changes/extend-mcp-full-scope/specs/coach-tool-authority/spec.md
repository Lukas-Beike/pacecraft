## ADDED Requirements

### Requirement: CA22 Full authority for named removing pairs and illness actions
The system SHALL let the full MCP authority confirm DELETE impact only for the (tool, action) pairs `MCP_FULL_DELETES` names, and an illness decision only when `illness_action` matches the server-derived effect (#4432). Every other removing spelling or illness decision stays denied for every MCP scope, and a new tool or spelling is denied by default.

#### Scenario: Pair matrix
- **WHEN** the matrix runs every named pair and every removing alias of the gate against `read`, `read_write` and `full`
- **THEN** only the named pairs pass, and only for `full`

#### Scenario: read_write unchanged
- **WHEN** a `read_write` MCP credential calls a delete, an archive or an illness action
- **THEN** it is denied as before

Evidence:
- unverified: implementation pending
