## 1. Gate and preparation

- [ ] 1.1 Wait until MCP slice 2 (#4397) is merged; rebase and re-derive the removal map and the eight shared dependencies on that `develop` revision
- [ ] 1.2 Record the athlete's decisions on G1, G8, G11, G12, G13 and G16 in this design and in #4404
- [ ] 1.3 Add counts-only diagnostics of archived planned units, stored messages and in-app receipts (input for G1 and the removal stage)

## 2. PR 1 – UI paths for Coach-only functions

- [ ] 2.1 G1 as decided (archived planned units in Bibliothek › Archiviert with a restore route, or the archive route and patch actions removed)
- [ ] 2.2 G2 "Befunde" from `session_report` on `/api/activities/{id}`; G3 performed-session fuelling and energy before
- [ ] 2.3 G4 plan-check notes on every planning receipt; G5 "Plan-Prüfung" read route and week tiles
- [ ] 2.4 G6 "Rückblick", G7 pace at heart rate, G8 and G11 as decided
- [ ] 2.5 G9 free Garmin exercise; G10 "Neu prüfen" / "Plan prüfen"; G14 conflict "Verschieben"
- [ ] 2.6 Parity test without `Coach only`/`neither`, the two fact-map checks, and an import-graph test that the MCP closure reaches no removed module (it lists the current offenders as an allowlist that PR 3 empties)
- [ ] 2.7 Browser specs for each new UI path and the affected browser selection

## 3. PR 2 – automations, push and chat UI

- [ ] 3.1 Remove the Coach tab, composer, `askCoach` callers, quick actions, chat routes, `/api/coach/*`, action proposals and the automatic-turn settings; four-tab navigation with `#coach` redirects
- [ ] 3.2 Remove auto turns, the morning turn, the Coach answer push and the push suppression; push tests for "Morgenwerte" and "Neue Einheit" at once
- [ ] 3.3 Move the shared frontend helpers out of `coach.js` before deleting it

## 4. PR 3 – providers, settings and turn machinery

- [ ] 4.1 Perform the eight moves of the shared dependencies first, each with its test
- [ ] 4.2 Remove provider clients, model selection, usage, credential fields, diagnostics provider part, conversation, jobs, streams, attachments and the model loop; empty the import-graph allowlist
- [ ] 4.3 Move the context budget and selection tests to the MCP result of `read_coach_context`
- [ ] 4.4 Remove the live eval, its guard rule, `FAKE_OPENAI_KEY` and the `.env.example` entries; G12/G13 as decided

## 5. PR 4 – data removal stage

- [ ] 5.1 Removal stage per D3 with its state, diagnostics counts and the receipt allowlist derived from `turn_undo.py` and `change_receipts.py`
- [ ] 5.2 Evidence tests: populated v34 database, forced failure rolls back, same-build restart writes nothing, restore of an older backup runs the stage, undo of a pre-removal turn still works, export without `messages.jsonl`
- [ ] 5.3 `docs/schema-history.md`, `docs/kv-catalogue.md` (regenerated), `docs/operations.md`

## 6. PR 5 – docs, instructions and archive

- [ ] 6.1 AGENTS.md, README and docs per D5 with word counts not grown (`instruction_words` baseline lowered, never raised)
- [ ] 6.2 `npm run openspec -- validate --all --strict --no-interactive`; archive this change and delete the archived folder
