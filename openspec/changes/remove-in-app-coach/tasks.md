## 1. Decisions before phase 4

- [x] 1.1 Record the athlete's decisions on G1, G8, G11, G12, G13, G16, G19, G21, G23, G25 and the remote OpenAI conversation in this design and in #4404
- [ ] 1.2 Record the orchestrator's decision on dropping `coach_action_proposals` in phase 7
- [ ] 1.3 Add counts-only diagnostics of archived planned units, plan drafts, stored messages and in-app receipts

## 2. Phase 4 – UI parity

- [x] 2.1a Kalender: G4 plan notes on receipts (#4490, #4495, #4497), G5 Plan-Prüfung (#4498), G9 free Garmin exercise (#4492), G10 Neu prüfen (#4500)
- [ ] 2.1 Kalender: G1, G21 and G25 as decided; matrix rows split so `OPEN_GAPS` tracks G21 and G25
- [ ] 2.2 Sessions and Analyse: G2 Befunde, G3 performed-session fuelling, G6 Rückblick, G7 pace at heart rate, G8 and G11 as decided
- [ ] 2.3 Ernährung: G22 estimate entry; G12/G13 as decided
- [x] 2.4a Parity test re-keyed to `MCP_SCOPES` (#4493) and the plan-check label check (#4495)
- [ ] 2.4 The `session_report` label check (with G2), an empty `OPEN_GAPS`, and the import-graph test with its allowlist
- [ ] 2.5 Browser specs for each new UI path; run the affected browser selection

## 3. Phase 6 – code removal (release 2.3.0)

- [ ] 3.0 Prepare every phase 6 PR with auto-merge off; report to the orchestrator when all are green; the orchestrator merges them as one batch outside 10:30–12:30 UTC and dispatches 2.3.0
- [ ] 3.0a Each PR writes the deltas of the capabilities it changes (proposal, phase 6 list, including the CC16 and MU18 removals) in its own change and archives them with it; it moves the matching deltas out of this change (coach-conversation, model-selection-and-usage, notifications, MD22), so this change keeps only BR-R1 for phase 7

- [x] 3.0b Slice 1: the notifications and MD22 deltas moved to `remove-coach-chat-ui` and were archived with the chat UI removal
- [x] 3.0c Slice 2: the coach-conversation deltas, MU1 to MU3, MU5, MU16 to MU18, CP9 and the label photo moved to `remove-coach-routes-and-worker` and were archived with the routes and worker removal
- [x] 3.0d Slice 3: the specs, schemas, dispatch and handlers of the 13 tools no MCP scope offered were removed with the change `remove-chat-only-tools`
- [x] 3.1 Chat UI, automations and Coach push removed; the switch-off's `IN_APP_COACH`, CC16 and MU18 removed with them (slices 1 and 2)
- [x] 3.0e Slice 4: the model providers, settings, usage, `OPENAI_*` and `ANTHROPIC_*` configuration and the remote OpenAI delete of the purge removed with the change `remove-model-providers`; the stored OpenAI conversation stays at the provider (athlete, 2026-12-05)
- [ ] 3.2 The moves of D1 first (move 5 only its wiring and import, fail-closed, D2), each with its test; then providers, settings, conversation, jobs, streams, attachments, the model loop and the live eval removed; the import-graph allowlist is empty (providers, settings and the live eval are done with slice 4; the import-graph allowlist is open)
- [x] 3.3 Slice 5: the classifier pieces of `write_gate.py` and the write gate with one authority model (D2), wording guards MCP reaches kept as denials, with the change `single-write-authority` (its Fable security review is open); no context test targeted the Coach turn any more, so none moved to `read_coach_context`
- [x] 3.4 AGENTS.md, README and docs per D5 with word counts not grown (`instruction_words` baseline lowered, never raised)

## 4. Phase 7 – data deletion migration

- [ ] 4.1 Migration step per D4 with the current DDL without `messages`
- [ ] 4.2 Evidence: populated upgrade from the v26 baseline, rollback on failure, same-build restart, restore of an older backup, undo of a pre-migration turn, an MCP-staged draft committed after the migration, no statement naming `messages`
- [ ] 4.3 `docs/schema-history.md`, regenerated schema reference and kv catalogue, `docs/operations.md`
- [ ] 4.4 `npm run openspec -- validate --all --strict --no-interactive`; archive this change and delete the archived folder
