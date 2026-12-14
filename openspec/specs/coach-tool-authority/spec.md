# coach-tool-authority Specification

## Purpose

Describe the executable tool catalog the MCP endpoint offers, the credential-scope write gate, effect boundaries and durable receipts. The catalog holds nutrition, body, profile, change-history, undo and provider-refresh tools; plan, calendar, competition, check-in, zone and every other training tool left with the training features (#4866). Fuelcraft writes nothing remote through a tool.

## Requirements

### Requirement: CA1 Complete owned tool capability catalog
The system SHALL classify every offered tool by its schema, concrete owner, effect, authorization policy and receipt kind, and SHALL reject calls to tools unavailable to the credential.

#### Scenario: Registered capabilities
- **WHEN** the tool contracts are built
- **THEN** profile, body, nutrition, history, refresh and undo tools each have an owner and effect policy; a mutation requiring an effect receipt has a receipt label.

#### Scenario: Unavailable or unknown tool
- **WHEN** a client calls an unknown name or a tool its credential scope does not offer
- **THEN** the call fails before domain dispatch and cannot introduce an unregistered write path.

Evidence: `backend/coach/capabilities.py`, `backend/coach/tool_registry.py`, `backend/coach/tool_specs.py:TOOL_SPECS`; `tests/test_coach_tool_dispatch.py`, `tests/test_coach_tool_coverage.py`.

### Requirement: CA2 Exact effect scope of a write call
The system SHALL require each mutating call to carry a validated `_request` envelope (summary, target, object/domain scope, bounded period, constraints) and to name the objects it changes.

#### Scenario: Grounded local action
- **WHEN** a write call carries a valid envelope and live object scope
- **THEN** the server binds the operation to its authorized local targets and passes the validated scope to its domain service.

#### Scenario: Out-of-scope object or period
- **WHEN** a requested edit names a different target ID or affects dates outside its inclusive authorized period
- **THEN** scope validation rejects it rather than widening authority from the client's summary.

#### Scenario: Request envelope bounds
- **WHEN** a mutating call carries its `_request` envelope (fields and schema bounds in `openspec/COACH_TOOLS.md`, generated)
- **THEN** the validator rejects a field set other than the required fields, an unknown `target`, a blank or over-long `summary`, scope item or constraint, and a `period` whose ISO dates are not 0 to 730 days apart.

Evidence: `backend/coach/authorization.py`, `backend/coach/tool_preparation.py:CoachStructuredToolPreparationService.prepare`; `tests/test_coach_tool_preparation.py`, `tests/test_coach_scope_boundaries.py`.

### Requirement: CA3 Direct local writes under the credential's scope
The system SHALL permit ordinary bounded local changes of a Schreibend MCP credential without an extra confirmation, while retaining scope and domain validation, and SHALL deny every write of a Lesend credential.

#### Scenario: Reversible local create or edit
- **WHEN** a Schreibend call makes an ordinary profile, nutrition-diary, template, product or body change
- **THEN** it executes the corresponding local service and returns its actual local result.

#### Scenario: Read-only credential
- **WHEN** the credential is Lesend (the only level scheduled client runs use) or a former `read_write` one, and the client sends a write call
- **THEN** the gate denies it with `mcp_scope_denied` before any other rule, counts nothing and writes nothing.

#### Scenario: Natural-language interpretation boundary
- **WHEN** a call arrives with any summary, paraphrase or instruction
- **THEN** the gate reads only the tool, its arguments, the turn's counters and the credential's scope; no text grants, widens or revokes a write.

Evidence: `backend/coach/write_gate.py:check_write`, `backend/coach/mcp_writes.py`; `tests/test_coach_write_gate.py`, `tests/test_mcp_writes.py`.

### Requirement: CA4 Named removing pairs and bulk kinds
The system SHALL pass a local delete or archive only as a (tool, action) pair `MCP_FULL_DELETES` names, and a bulk change only for a tool `MCP_FULL_ALLOWED` names for bulk; every other removing spelling, bulk change or unnamed tool SHALL be denied, never confirmed by a model or by wording.

#### Scenario: Small edit versus delete
- **WHEN** a Schreibend turn updates a few local records
- **THEN** ordinary edits proceed; an action that removes records (`delete`, `archive`, a `replace`, a forget or clean-up) passes only as a named pair (`delete_nutrition_entry`, `delete_nutrition_template`) and is otherwise denied with `impact_not_confirmed`.

#### Scenario: Unnamed tool or spelling
- **WHEN** a tool, action or removing spelling no table names is called, or the credential is Lesend
- **THEN** the server denies the destructive or bulk call without opening its write transaction, adding a durable effect receipt or claiming a save.

Evidence: `backend/coach/write_gate.py:MCP_FULL_ALLOWED`, `backend/coach/write_gate.py:MCP_FULL_DELETES`, `backend/coach/write_gate.py:call_impact`; `tests/test_coach_write_gate.py`.

### Requirement: Tool-specific bulk threshold
A write tool MAY declare that it counts as a bulk change from a lower number of records than the general threshold; a call reaching that number SHALL pass only for a tool `MCP_FULL_ALLOWED` names for bulk, failing closed like any bulk change. Filling product gaps counts as bulk from two products, and copying meals as drafts from two meals; planning a week template (`apply_week_template`) is always bulk, capped at 30 drafts per call over MCP (athlete, 2026-12-14, #5004).

#### Scenario: Several products filled
- **WHEN** a Schreibend credential fills gaps of two or more products in one call
- **THEN** it passes as one bulk change with an undo snapshot (#4595); a Lesend credential is denied before any write.

#### Scenario: One product filled
- **WHEN** a Schreibend credential fills gaps of one product, also with values from several origins or in a second attempt within the turn
- **THEN** it is no bulk change, because products count by id; the write still shows a receipt.

Evidence: `backend/coach/write_gate.py:call_impact`, `backend/coach/tool_specs.py:BULK_FROM`; `tests/test_coach_write_gate.py`.

### Requirement: CA5 No remote write through a tool
The system SHALL perform no remote write through a tool: a call with `remote_write: true` is denied for every credential, a full resync is never started over MCP, and only a normal provider refresh (a read) is offered. The Garmin and Wahoo body pushes run after a body entry commits, under their own rules, never as a tool step.

#### Scenario: Remote flag
- **WHEN** a call carries `remote_write: true`
- **THEN** it is denied with `remote_not_requested` and nothing is written or queued.

#### Scenario: Full resync
- **WHEN** `start_provider_refresh` asks for a full resync
- **THEN** it is denied with `full_resync_not_requested`; the full resync stays the athlete's own action in the app.

Evidence: `backend/coach/write_gate.py:_check`, `backend/coach/write_gate.py:_check_provider_job`; `tests/test_coach_write_gate.py`.

### Requirement: CA6 Meal and product definitions are saved directly
The system SHALL save a reusable meal or product definition directly with a receipt and whole-turn undo, without an approval card.

#### Scenario: Definition save
- **WHEN** a Schreibend call saves a meal template or a product
- **THEN** it is saved locally, shown as a receipt with whole-turn undo, and an invalid definition is rejected without a partial effect.

Evidence: `backend/coach/athlete_record_tools.py:CoachAthleteRecordToolService`; `tests/test_coach_tool_coverage.py:test_confirmed_product_is_saved_locally_through_authorized_coach_receipt`, `tests/test_coach_tool_coverage.py:test_saved_meals_run_through_authorized_coach_and_receipts`.

### Requirement: CA7 Idempotent calls
The system SHALL return the cached receipt for a repeated identical call and reject a reused call ID with a changed effect.

#### Scenario: Same effect with another call ID
- **WHEN** a non-read tool repeats a successful effect in the same durable turn
- **THEN** the stored result is replayed rather than executing the write again, marked `replayed: true` with a notice that nothing new was saved.

#### Scenario: Changed call
- **WHEN** the same call ID carries a different effect
- **THEN** the call fails with 409 `tool_call_conflict`.

Evidence: `backend/coach/tool_replay.py`, `backend/coach/tool_call_metadata.py`; `tests/test_coach_tool_replay.py`, `tests/test_coach_tool_call_metadata.py`.

### Requirement: CA9 Truthful durable receipts and supported undo
The system SHALL persist actual tool outcomes and confirmed change references, distinguish local effects from sync jobs, and expose whole-turn undo only when every applied effect is fully tracked.

#### Scenario: Successful local change
- **WHEN** an authorized local write commits
- **THEN** the receipt includes its effect label and change summary.

#### Scenario: Not fully tracked
- **WHEN** a turn includes an effect that change history does not fully track
- **THEN** its receipt appears without a whole-turn undo; supported individual undo flows remain distinct.

#### Scenario: Partial failure
- **WHEN** one effect succeeds and another step fails
- **THEN** receipts retain the successful effects and the unresolved failure without treating unrelated success as repair of the failed step.

Evidence: `backend/coach/change_receipts.py`, `backend/coach/turn_undo.py`; `tests/test_coach_change_receipts.py`, `tests/test_server_coach_turn_undo.py`.

### Requirement: CA10 Validated repair dependencies
The system SHALL reject malformed tools without partial effects and permit repairs within the original authority.

#### Scenario: Repairable local validation failure
- **WHEN** a client corrects invalid arguments or stale local state after rereading current references
- **THEN** it can retry within the same authorized scope; a successful unrelated object or period does not erase an unresolved failure.

#### Scenario: Undo of a change
- **WHEN** the client calls `undo_training_change` for a change of its own credential
- **THEN** a preview binds the current state and an apply with the preview's `confirm` digest restores it atomically (change-history-and-undo).

Evidence: `backend/coach/outcomes.py`, `backend/coach/undo_tools.py`; `tests/test_coach_repair_outcomes.py`, `tests/test_coach_repair_keys.py`.

### Requirement: CA12 Gate decision order and denial result
The write gate SHALL decide every non-read tool call in one fixed order and SHALL answer a denied call with a not-performed result that is neither executed nor recorded as a step.

#### Scenario: Decision order
- **WHEN** a call reaches the gate
- **THEN** the gate checks in this order: a Lesend credential is `mcp_scope_denied` for every write; an ungated tool (`start_provider_refresh`) is allowed unless it asks for a full resync; a tool without a gate domain is `unknown_tool`; a remote write is `remote_not_requested`; a delete, bulk change or unnamed action passes only as `MCP_FULL_DELETES`, `MCP_FULL_ALLOWED` and `MCP_FULL_ACTIONS` name them (`impact_not_confirmed`); only then the call counts as a write with its records; last, a tool whose MCP scope does not offer it is `mcp_scope_denied`.

#### Scenario: Denial result
- **WHEN** the gate denies a call
- **THEN** the client receives `{"ok": false, "status": "not_performed", "reason": "write_not_authorized", "gate_reason": <reason>, "message": <guidance>}` stating that nothing was saved or sent, and no step is recorded.

Evidence: `backend/coach/write_gate.py:check_write`, `backend/coach/mcp_writes.py:_denied`; `tests/test_coach_write_gate.py`, `tests/test_coach_turn_write_gate.py`.

### Requirement: CA18 Tool failure result
The system SHALL turn every failed tool call into a result the client can act on, record it as a failed step, and never pass the text of an unexpected error to the client or the log.

#### Scenario: Result shape
- **WHEN** a tool call fails with an application error
- **THEN** the result is `{"ok": false, "reason", "error"}` with the error's reason and German message; an error without a reason gets `tool_arguments_invalid` for status 400, else `tool_failed`.

Evidence: `backend/coach/tool_failures.py`; `tests/test_coach_tool_failures.py`.

### Requirement: CA20 The credential scope is the one write authority
The system SHALL decide a tool call over MCP by the credential's scope and the deterministic guards of the gate alone: a Lesend credential writes nothing, and a Schreibend one only what the tables of the gate name; there is no stored athlete message, impact classifier or other confirmation, and a decision that once depended on one is an explicit denial.

#### Scenario: Ordinary local write over MCP
- **WHEN** an MCP call with a `full` credential ("Schreibend", #4519) makes an offered local write
- **THEN** `check_write` admits it under the credential's scope and the scope, object and period checks still apply.

#### Scenario: Guard that does not know MCP
- **WHEN** a call needs a confirmation that no table grants (a delete or archive no pair names, a bulk change of an unnamed tool, a remote write, a full resync)
- **THEN** the MCP call is denied, so a guard added later fails closed for MCP.

#### Scenario: Tool without an MCP scope
- **WHEN** a tool spec names no MCP scope
- **THEN** the tool is not offered over MCP, and the gate denies it last with `mcp_scope_denied`.

Evidence: `backend/coach/write_gate.py:check_write`, `backend/coach/tool_specs.py:MCP_SCOPES`; `tests/test_coach_write_gate.py`, `tests/test_mcp_writes.py`.
