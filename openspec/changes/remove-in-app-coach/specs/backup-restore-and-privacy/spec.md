## ADDED Requirements

### Requirement: BR-R1 One-time removal of retired Coach conversation data
After the in-app Coach removal the server SHALL delete, once per removal version and inside one transaction, every `messages` row, the retired Coach and model kv keys, open Coach action proposals, the OpenAI and Anthropic credential fields and every provider continuation and dialogue field of an in-app Coach receipt, keeping receipt change lists, change history, plans and every other athlete record (named exception, athlete 2026-11-30, #4404).

#### Scenario: Upgrade with stored conversations
- **WHEN** the first release without the in-app Coach starts on a schema v34 database that holds messages, Coach kv keys, proposals and in-app receipts
- **THEN** the removal stage leaves zero `messages` rows, none of the retired kv keys and no pending proposal, keeps every `coach_commands` row with its tracked changes so "Verlauf der Änderungen" and turn undo still work, keeps `change_history` unchanged, keeps the schema version at 34 and records a completed state with counts only

#### Scenario: Failure rolls back
- **WHEN** any delete or receipt rewrite of the stage fails
- **THEN** the transaction rolls back, nothing is deleted, the state records `failed` without content and the stage runs again on the next start

#### Scenario: Restore of an older backup
- **WHEN** the athlete restores a backup written before the removal (it holds conversations and no completed removal state)
- **THEN** the restore validates and promotes it unchanged as today, and the removal stage then runs on it like on an upgraded database

#### Scenario: Same-build restart
- **WHEN** the server restarts after a completed removal
- **THEN** the stage finds its completed state, deletes nothing and writes nothing

#### Scenario: Export and diagnostics
- **WHEN** the athlete downloads the privacy export or a diagnostics report after the removal
- **THEN** the export has no `messages.jsonl`, and diagnostics show the stage's status and counts only, never message text, receipts or keys

Evidence:
- `backend/sync/profile_weekly_plan_removal.py` (precedent: a once-per-version stage of the canonical backfill worker that runs again on a restored older backup)
- `backend/db/coach_store.py` (`messages` and `coach_commands` access)
- `docs/kv-catalogue.md` (retired keys)
