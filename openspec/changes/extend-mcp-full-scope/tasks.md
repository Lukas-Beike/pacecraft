## 1. Design gate

- [x] 1.1 Fold the Fable design review of #4433 and the athlete's answers into the design

Spec placement (Fable on #4436): each implementation PR changes the main specs in place (PR A modified MD15 and CA21 instead of adding MD21). The deltas here describe the design only; when PR C lands, this change folder is removed rather than archived, so no requirement is duplicated.

## 2. PR A: syncs without the window

- [ ] 2.1 Drop the window for full plan syncs, Garmin pushes and the complete competition manifest (refused while a competition is in conflict); keep scopes, limits, caps, counts; tests
- [ ] 2.2 Illness sync to Intervals.icu as a bounded remote sync with a push naming action and dates; test

## 3. PR B: illness actions

- [ ] 3.1 `illness_action` (override, end, shorten, end_pause, approve_return) for full only; server-derived effect, mismatch refusal and rollback; one shared cap of 3 per 24 h; push with action and dates; receipt note on a synced pause; tests per action and refusal

## 4. PR C: deletes and archives

- [ ] 4.1 `MCP_FULL_DELETES` (tool, action) pairs; `MCP_FULL` on the three delete tools; pair matrix against read, read_write and full
- [ ] 4.2 Snapshots of competitions, meals and meal templates with remote links, tombstones and labels; one undo mechanism per kind; removed rows counted from the snapshot diff; own turn per call
- [ ] 4.3 Delete plus sync: undo restores unlinked and pending after a sync; sync receipt and push count MCP-caused deletions
- [ ] 4.4 MCP card lists every undoable destructive turn within retention; evening digest push with a revoke link

## 5. Contracts and docs

- [ ] 5.1 AGENTS.md exception rewritten word-neutral (never-list: body, skinfold, feedback, zone, session deletes, product clean-up, conflict resolution, full resync)
- [ ] 5.2 docs/setup.md (capabilities, caps, conditions, #3141 purge versus snapshot retention), main specs modified, regenerate docs, `npm run openspec -- validate --all --strict`
- [ ] 5.3 Fable code review per PR before merge
