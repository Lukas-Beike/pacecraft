## ADDED Requirements

### Requirement: CA22 Full authority for named deletes and illness actions
The system SHALL let `MCP_FULL_ALLOWED` confirm DELETE impact only for the named full-scope delete and archive tools and actions (#4432), and an illness decision only when the call carries the matching `illness_action`; every other delete, archive or illness decision stays denied for every MCP scope, and a new tool stays denied by default.

#### Scenario: Deny matrix
- **WHEN** the deny matrix is generated from `TOOL_SPECS`
- **THEN** every delete or archive tool and action is either named with the DELETE kind or denied, and the illness kinds appear only with `illness_action`

#### Scenario: read_write unchanged
- **WHEN** a `read_write` MCP credential calls a delete, an archive or an illness action
- **THEN** it is denied as before

Evidence:
- unverified: implementation pending
