# Tasks

## 1. Design (this PR)

- [x] 1.1 Inspect the Coach gate, execution, receipts, auth and rate-limit sources and record the revision in design.md
- [x] 1.2 Write proposal, design and the `mcp-desktop-interface` spec delta
- [x] 1.3 Run `npm run openspec -- validate add-mcp-desktop-interface --strict --no-interactive`

## 2. Slice 1: read tools, credential, docs (after design review)

- [ ] 2.1 Credential create/list/revoke with password re-entry, hash-only storage, revocation on restore and purge (MD2)
- [ ] 2.2 `POST /mcp` JSON-RPC transport with network, origin, bearer, rate-limit and maintenance checks and request logging (MD1, MD6)
- [ ] 2.3 Read-tool surface derived from the dialogue catalog with the schema-equality test (MD3)
- [ ] 2.4 Desktop bridge script with URL policy and tests (MD7)
- [ ] 2.5 Settings section; `docs/setup.md`, `README.md`, regenerated `docs/api-routes.md`
- [ ] 2.5a Phone setup in `docs/setup.md` (MD8): separate OS user, coaching folder, token file permissions, lockdown settings and strict MCP config as a checked example, base URL (LAN or tailnet name), Remote Control start verified against current Claude Code docs, machine-on and cloud-session notes
- [ ] 2.5b Preferred container variant (design D2b): `docs/examples/coach-container/Dockerfile` and `compose.yaml` (non-root, read-only, one `~/.claude` volume, no other host mount, restart policy, lockdown settings), one-time `/login` steps, egress note, TTY and unattended Remote Control marked unverified; run `docker compose config` on the example where available and record it otherwise as a gap; no CI build
- [ ] 2.6 Focused tests, Ruff, mypy, affected browser tests; record unavailable checks as gaps

## 3. Slice 2: write tools under the gate

- [ ] 3.1 MCP authority, write surface filter with a named reason per excluded tool (MD3, MD4)
- [ ] 3.2 MCP turns as `coach_commands` rows, gate seeding, replay, receipts, readers that skip them (MD5)
- [ ] 3.3 Tests for every tier row of design D6, including denial without effect
- [ ] 3.4 Archive this change into the main specs and delete the archived folder
