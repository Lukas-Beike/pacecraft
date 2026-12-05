## ADDED Requirements

### Requirement: BR-R1 Retired Coach conversation data is deleted by a schema migration
After the in-app Coach code is removed, a versioned, transactional migration of its own release SHALL delete the retired conversation data: `messages` with its attachments, provider state, usage and captured provider requests, the conversation text of in-app receipts, and provider conversation ids. It SHALL keep the `coach_commands` change lists, `change_history` and `coach_plan_artifacts` (named exception, athlete 2026-11-30, #4404; no export).

#### Scenario: Populated upgrade from the baseline
- **WHEN** a populated database at the frozen v26 baseline (or any accepted later schema) with messages, attachments, provider keys, usage, in-app and `mcp:` receipts and plan drafts is upgraded
- **THEN** the current schema has no `messages` table and none of the retired keys or fields, every `coach_commands` row keeps its change list (an `mcp:` row is byte-identical), `change_history` and `coach_plan_artifacts` keep every row, a `conversation_id` is NULL unless it starts with `mcp:`, undo of a pre-migration Coach turn still works, and an MCP-staged draft is still committed by its credential

#### Scenario: In-app receipts keep only what undo needs
- **WHEN** the migration rewrites a non-`mcp:` `coach_commands` receipt
- **THEN** only its change summary and each step's tool, changes, record ids, snapshot and result status remain, and a `conversation_id` that does not start with `mcp:` is NULL

#### Scenario: Failure rolls back
- **WHEN** any statement of the migration step fails
- **THEN** the savepoint rolls back, the database keeps its previous schema and content unchanged, and startup reports the failure without partial modification

#### Scenario: Same-build restart
- **WHEN** the server restarts on the migrated database
- **THEN** the schema is current, nothing is migrated again and nothing is written

#### Scenario: Restore of an older backup
- **WHEN** the athlete restores a backup written before the migration
- **THEN** the restore validates it as today and the upgrade runs the deletion on it before promotion completes

#### Scenario: Export and diagnostics
- **WHEN** the athlete downloads the privacy export or a diagnostics report after the migration
- **THEN** neither contains conversation text or attachments, and diagnostics show only the schema version and counts

Evidence:
- `backend/db/coach_store.py` (`messages`, attachments as a JSON column, `coach_commands`)
- `backend/db/migrations.py` (`UPGRADE_STEPS`, savepoint)
- `docs/kv-catalogue.md` (retired keys)
