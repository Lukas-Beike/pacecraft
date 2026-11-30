## 1. Design gate

- [ ] 1.1 Revise the design with the independent security review's findings (Fable advisor) before any code

## 2. Credential and surface

- [ ] 2.1 Add the `full` scope: `confirm_full`, one full credential, the /32 client binding at admission, 30-day idle expiry, no scope change route; tests
- [ ] 2.2 Add `MCP_FULL` to the listed tool specs and the surface; deny-list tests for deletes, archives, full resync, Wahoo writes and conflict resolution
- [ ] 2.3 Card: marked "Vollzugriff" chip and the create confirmation; browser selection per pacecraft-browser-tests where available, gaps recorded

## 3. Authority

- [ ] 3.1 `MCP_FULL_AUTHORITY` with the fixed verdict (planning bulk, named approval, no delete) in `check_write`; tests per domain
- [ ] 3.2 Approval binding to the latest named preview (age, single use, `approved`); tests
- [ ] 3.3 Illness block stays for every MCP scope, with guidance naming the app; tests
- [ ] 3.4 Envelope: client-set target, `remote_write` and `sync_scope` only for the full remote tools, validated by the Coach's preparation; tests

## 4. Caps and visibility

- [ ] 4.1 Persisted daily caps in `mcp_write_state`; restart test
- [ ] 4.3 Undo snapshot before each bulk or whole-plan call and restore in the whole-turn undo; tests
- [ ] 4.2 "Vollzugriff" mark in "Änderungen über MCP" and the `mcp_action` push; tests

## 5. Contracts and docs

- [ ] 5.1 AGENTS.md exception rewritten word-neutral (instruction word ratchet)
- [ ] 5.2 README, docs/setup.md (trusted clients only, digest pin, egress, two-factor login), the Remote Control path in AGENTS.md, specs; regenerate docs
- [ ] 5.3 Run the affected tests, ruff, mypy and `npm run openspec -- validate --all --strict`; record unavailable checks as gaps
- [ ] 5.4 Fresh security review of the code before merge
