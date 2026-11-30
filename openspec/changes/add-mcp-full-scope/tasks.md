## 1. Design gate

- [x] 1.1 Fold the Fable design review of #4406 (GO with required changes) and the orchestrator's decisions into the design

## 2. Credential and binding

- [ ] 2.1 `full` scope: `confirm_full`, one full credential, 30-day idle expiry, no scope change route, revoke cancels queued MCP jobs; tests
- [ ] 2.2 Client address binding: refused addresses at create (gateway, trusted proxy, loopback, own); peer check before refund and last-used touch and again under the lock; wrong-peer count and push; tests
- [ ] 2.3 Card: marked "Vollzugriff" chip, address field, create confirmation, warning without push subscription; browser selection per pacecraft-browser-tests where available, gaps recorded

## 3. Authority

- [ ] 3.1 `MCP_FULL_ALLOWED` inside `check_write`; deny matrix generated from `TOOL_SPECS`; `remote_write` forced off outside the three sync tools; tests
- [ ] 3.2 Every full-scope call, refresh included, through the write lock with scope and peer re-check and a receipt; tests
- [ ] 3.3 Approval binding to the latest named preview (age, single use, `approved`), never ending an approved illness pause; tests
- [ ] 3.4 Illness: no override for any MCP scope; an MCP check-in never clears or shortens a reported illness; tests
- [ ] 3.5 Archive inside replace bounded to the one superseded plan; one denial test per removing action or status alias

## 4. Caps, syncs, snapshot, visibility

- [ ] 4.1 Rolling 24 h caps (3 bulk, 3 approvals, 4 remote syncs, 4 refreshes), reserved before the call or job, never refunded for remote, retries not counted; restart test
- [ ] 4.2 Bounded syncs: scopes `created`/`selected`, today to today+28, at most 14 remote deletions, Garmin removal at most 7 own future workouts; counts in receipt and push; tests
- [ ] 4.3 Snapshot under `mcp_snapshot:<turn>` with reference and sha256, 2/4 MiB limits, 30 days and newest 3, purge, all-or-nothing undo with revision check; tests
- [ ] 4.4 "Vollzugriff" mark, always-on `mcp_action` push (syncs, approvals, bulk, cap hits, wrong peer), diagnostics counts; tests

## 5. Contracts and docs

- [ ] 5.1 AGENTS.md exception rewritten word-neutral, covering the remote-write and replan bullets and the Remote Control path
- [ ] 5.2 README, docs/setup.md (conditions for full scope, macvlan note), specs; regenerate docs
- [ ] 5.3 Run the affected tests, ruff, mypy and `npm run openspec -- validate --all --strict`; record unavailable checks as gaps
- [ ] 5.4 Fresh security review of the code before merge
