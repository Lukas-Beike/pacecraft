## 1. Design gate

- [ ] 1.1 Fold the independent security review (Fable) of this design into it before any code

## 2. Syncs without the window (smallest first)

- [ ] 2.1 Drop the date window for full plan syncs, Garmin pushes and the competition manifest; keep scopes, deletion limits, caps and counts; update MD15/MD21, tests

## 3. Illness actions

- [ ] 3.1 `illness_action` on plan writes, `save_checkin` and `apply_adaptive_replan` for full only; cap 3 per 24 h, push, history; tests per action and per refusal

## 4. Deletes and archives

- [ ] 4.1 DELETE kind for the named tools and actions; `MCP_FULL` on the three delete tools; deny matrix extended
- [ ] 4.2 Snapshots of nutrition, template and competition rows; own turn per delete call; all-or-nothing undo; cap 10 records per 24 h; push with counts; tests

## 5. Contracts and docs

- [ ] 5.1 AGENTS.md exception rewritten word-neutral
- [ ] 5.2 docs/setup.md, MD14/MD15/CA21 modified, regenerate docs, `npm run openspec -- validate --all --strict`; unavailable checks recorded as gaps
- [ ] 5.3 Fable code review per PR before merge
