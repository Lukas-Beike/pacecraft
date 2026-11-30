# Tasks

## 1. Design (this PR)

- [x] 1.1 Inspect the Coach gate, execution, receipts, auth, restore and rate-limit sources and record the revision in design.md
- [x] 1.2 Write proposal, design, the `mcp-desktop-interface` spec delta and the `coach-tool-authority` delta
- [x] 1.3 Fold in the security review findings R1 to R8 and improvements 9 to 12
- [x] 1.4 Run `npm run openspec -- validate add-mcp-desktop-interface --strict --no-interactive`

## 2. Slice 1: read tools, credential, docs (after the design review)

- [ ] 2.1 Credential create/list/revoke with password re-entry, keyed digest, same-path failures, 90-day expiry, `no-store`, deletion inside the restore transaction, on APP_PASSWORD change and on purge, allowlist test for settings reads and exports (MD2)
- [ ] 2.2 `POST /mcp` transport: opt-in allowlist with startup refusals, 404 until enabled, request shape checks, bearer, separate failed-bearer bucket, rate limits, maintenance gate, request logging (MD1, MD6)
- [ ] 2.3a Coaching knowledge as MCP prompts, `get_coaching_playbook` and four skills (Skills extension, `skill://` resources with digests) from the Coach functions, with the equality and no-athlete-data tests (MD9)
- [ ] 2.3c MCP revision 2026-07-28 request rules and `server/discover`, legacy `initialize` kept (MD11)
- [ ] 2.3b Verify the session-analysis, nutrition and planning reads against the app screens and list gaps in the PR (MD10)
- [ ] 2.3 `mcp` field on tool specs with the excluded-by-default test; local read surface with the schema-equality test (MD3)
- [ ] 2.4 Client bridge with private-address, HTTPS-for-hostnames and token-file checks, and its tests (MD7)
- [ ] 2.5 AGENTS.md named exception (D8)
- [ ] 2.6 Mockups of the Settings section to the orchestrator; build the section only after the athlete's choice
- [ ] 2.7 `docs/setup.md`, `README.md`, regenerated `docs/api-routes.md`: client setups, topologies, opt-in allowlist
- [ ] 2.8 Phone setups (MD8): container variant with `docs/examples/coach-container/` (run `docker compose config` on it where available, otherwise record a gap; no CI build) and the VM fallback; Remote Control commands checked against current Claude Code documentation; TTY and unattended behaviour marked unverified
- [ ] 2.9 Focused tests, Ruff, mypy, affected browser tests; record unavailable checks as gaps

## 3. Slice 2: write tools under the gate

- [ ] 3.1 `mcp_origin` authority in the write gate; write surface allowlist (MD4, CA20)
- [ ] 3.2 One MCP turn as a `coach_commands` row with idle close, undo close, turn and daily budgets, replay, receipts, readers that skip it (MD5)
- [ ] 3.3 Local-only body entries over MCP; `mcp` change-history source and its label in the Coach context
- [ ] 3.4 Mockups of MCP turns in the history view to the orchestrator before building them
- [ ] 3.5 Tests for every tier row of design D6, including denial without effect
- [ ] 3.6 Archive this change into the main specs and delete the archived folder
