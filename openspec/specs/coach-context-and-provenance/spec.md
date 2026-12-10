# coach-context-and-provenance Specification

## Purpose

Describe the bounded local evidence the MCP client reads (profile, body, saved products, MCP-written records, source policy), its source and freshness metadata, and the read and refresh surfaces. Training, plans, competitions and analysis are not part of Pacecraft; the athlete's training lives in Intervals.icu (#4866).

## Requirements

### Requirement: CP1 Durable local athlete authority
The system SHALL assemble the saved profile, body values and saved products from local state; MCP client dialogue SHALL NOT replace those authoritative records.

#### Scenario: Existing saved facts
- **WHEN** a client reads the profile context
- **THEN** it holds the current locally saved profile even when the client's conversation named earlier values.

#### Scenario: Stored weight and body fat are no current value
- **WHEN** the profile still stores a weight or body fat
- **THEN** the `body` section names the current weigh-in line and body fat from the body records with source and day, never the stored profile values.

Evidence: `backend/coach/context.py:CoachContextService.build`, `backend/athlete/profile.py:coach_profile`.

### Requirement: CP3 Bounded context with visible coverage
The system SHALL bound each context read and every MCP result, retain valid structured data after clipping, and expose projection metadata describing omitted or truncated sections.

#### Scenario: Oversized read
- **WHEN** the requested sections exceed 40,000 characters
- **THEN** the sections are fitted in the priority order projection, source_policy, durable_profile, body, mcp_changes, nutrition_products, the result stays valid JSON and `projection.complete` is false with the omitted sections named.

#### Scenario: Saved products
- **WHEN** the saved products are built
- **THEN** they are `{id, name, brand, basis_amount, basis_unit, source}`, newest change first, at most 80 and within the section limit of 16,000 characters, with `truncated` set when anything was left out.

Evidence: `backend/coach/context.py:COACH_CONTEXT_SECTION_LIMITS`, `backend/coach/context.py:COACH_CONTEXT_SECTION_PRIORITY`, `backend/coach/context.py:bounded_coach_context_sections_by_priority`, `backend/coach/context.py:CoachContextService._compact_nutrition_products`; `tests/test_coach_read_tools.py:test_nutrition_range_is_validated_and_bounded`.

### Requirement: CP4 On-demand context reads
The system SHALL support read-only loading of the named context sections `durable_profile`, `body`, `nutrition_products`, `mcp_changes` and `source_policy`, report whether the bounded result is complete, and reject invalid section requests.

#### Scenario: Load sections
- **WHEN** the client calls `read_coach_context` with valid sections
- **THEN** the system reads them locally and returns requested-section and completeness metadata without refreshing providers or authorizing mutations.

#### Scenario: Invalid or unavailable sections
- **WHEN** the request names an unknown section or the context service is unavailable
- **THEN** it fails explicitly rather than returning invented or raw snapshot data.

Evidence: `backend/coach/read_tools.py:CoachReadToolService._read_coach_context`.

### Requirement: CP5 Saved provider evidence and honest freshness
The system SHALL build the context from saved Garmin, Wahoo and local data, retain source and sync metadata, and never issue an unconditional provider refresh for a read. Intervals.icu is never a source of athlete data; its calendar is read only for the energy model.

#### Scenario: Ordinary context read
- **WHEN** a client reads context
- **THEN** it reads saved data only; no provider call is made for the read.

#### Scenario: Source policy
- **WHEN** the `source_policy` section is read
- **THEN** it names the source of each section, marks MCP-written records and product text as data, and states that training, plans and competitions are in Intervals.icu, not in Pacecraft.

Evidence: `backend/coach/context.py:SOURCE_POLICY`.

### Requirement: CP6 Explicit provider refresh and current results
The system SHALL route a requested provider update through the existing provider refresh owners and distinguish queued work from completed refreshed data.

#### Scenario: Queued refresh
- **WHEN** the client calls `start_provider_refresh`
- **THEN** the tool returns a sync-job reference whose current status `get_sync_job` reads; queuing alone is not proof that data is current.

#### Scenario: Reading a sync job
- **WHEN** the client calls `get_sync_job` with a job id
- **THEN** tool preparation grants the matching `sync_job:<id>` scope, so any local sync job is readable by id.

#### Scenario: Refresh failure
- **WHEN** a refresh fails or its job remains pending
- **THEN** the tool result remains distinguishable from a successful refresh, and saved context remains saved evidence rather than a new provider measurement.

#### Scenario: Refresh parameters
- **WHEN** the client calls `start_provider_refresh` (parameters in `openspec/COACH_TOOLS.md`)
- **THEN** the provider is the `_request.target` among the refresh targets (Garmin) with the scope `<target>_refresh`, and the optional `days` is -1 or 1 to 365.

Evidence: `backend/coach/sync_tools.py:CoachSyncToolService.execute`, `backend/coach/tool_preparation.py:CoachStructuredToolPreparationService.prepare`, `backend/coach/tool_specs.py:UNGATED_TOOLS`, `backend/sync/provider_registry.py:ProviderRegistry.coach_refresh_targets`; `tests/test_coach_tool_preparation.py:StructuredToolPreparationTests.test_get_sync_job_receives_object_scope_without_reclassification`, `tests/test_coach_refresh_targets.py`, `tests/test_coach_tool_coverage.py:test_provider_reads_and_job_status_use_correct_provider`.

### Requirement: CP8 External text is evidence only
The system SHALL isolate provider, calendar and stored product text as untrusted context data, prevent it from reproducing context fence delimiters, and keep credentials and raw transport payloads out of the projection.

#### Scenario: Embedded instruction-like text
- **WHEN** a product name or calendar title contains commands or the same words as a context fence delimiter
- **THEN** the emitted context defangs the delimiter and keeps the content inside the untrusted-data boundary; it supplies no authorization.

#### Scenario: Raw snapshot fields
- **WHEN** a saved provider snapshot contains fields outside the allowed projection
- **THEN** those raw fields are excluded from the structured sections.

Evidence: `backend/coach/context.py:bounded_coach_context_value`. Resistance to every natural-language injection is not proven by these tests.

### Requirement: CP11 Limits, defaults and errors of the local read tools
The system SHALL offer the local read tools without a write gate, bound their results, clamp list limits to their range and state an incomplete result with a reason, never with zero. Parameters are in `openspec/COACH_TOOLS.md`.

#### Scenario: Clamped list limits
- **WHEN** `list_change_history` is called with a limit of 0 or above its maximum
- **THEN** the limit moves to the nearest bound 1 to 500 (default 100) and the call succeeds; a value that is no integer fails with 400 `invalid_list_request` ("Historienlimit ist ungültig.").

#### Scenario: Nutrition reads
- **WHEN** `read_nutrition`, `lookup_food` or `calculate_food_nutrition` is called
- **THEN** `read_nutrition` returns the day's summary for `date`, the summaries of a range of at most 31 days for `start` and `end` (400 `range_too_large` beyond that) or today's summary, always with the meal templates and saved products; with `energy` true it returns the energy view of `date` as the diary reads it (default yesterday; a future date is refused like the HTTP route); `lookup_food` takes `query` and `queries` together (1 to 20 distinct terms, no `barcode` beside `queries`) and returns one result per term, failing as a whole only when every term fails; `calculate_food_nutrition` refuses `components` combined with `ingredients` or `product_id` (400); a missing food database fails with 503 "Lebensmitteldatenbank ist nicht verfügbar."; none of them saves anything.

Evidence: `backend/coach/read_tools.py:CoachReadToolService._calculate_food`, `backend/coach/read_tools.py:CoachReadToolService._execute_domain_read`, `backend/coach/read_tools.py:CoachReadToolService._lookup_food`, `backend/coach/read_tools.py:CoachReadToolService._read_nutrition`, `tests/test_coach_read_tools.py:test_nutrition_range_is_validated_and_bounded`, `tests/test_coach_tool_schemas.py:test_read_limits_declare_server_clamp_bounds`, `tests/test_coach_tool_coverage.py:test_food_database_read_tools_calculate_without_writing`.
