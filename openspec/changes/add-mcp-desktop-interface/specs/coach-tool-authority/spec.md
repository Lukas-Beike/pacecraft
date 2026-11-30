# Spec Delta

## ADDED Requirements

### Requirement: CA20 MCP origin authority
The system SHALL treat a Coach tool call over MCP as its own origin (athlete decision 2026-11-30, #4389): the athlete's MCP credential replaces the stored athlete message only for offered ordinary local writes without delete or bulk impact; the authority is marked `mcp_origin`, never `athlete_started`, and has no classifier, remote request or approval.

#### Scenario: Ordinary local write over MCP
- **WHEN** an MCP call with a `read_write` credential makes an offered local write within the MCP budgets
- **THEN** `check_write` admits it under the MCP authority and the Coach's scope, object, period and plan checks still apply

#### Scenario: Guard that does not know MCP
- **WHEN** a guard decides by `athlete_started`, the impact classifier, the athlete's sync wording or an approval
- **THEN** the MCP call is denied, so a guard added later fails closed for MCP

#### Scenario: Tool without an MCP scope
- **WHEN** a tool spec names no MCP scope
- **THEN** the tool is not offered over MCP

Evidence:
- missing: added by slice 2 (`backend/coach/write_gate.py`, `backend/coach/tool_specs.py`, tests)
