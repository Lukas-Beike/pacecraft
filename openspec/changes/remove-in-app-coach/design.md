## Context

Issue #4404 (epic #4403) removes the in-app Coach. The athlete's binding
decisions (2026-11-30):

1. The automatic morning check-in and automatic session analysis (#4274/#4275)
   are dropped without replacement; the athlete starts both through MCP.
2. Every function that today exists only through the Coach gets a UI path
   before the Coach goes; a doubtful one goes back to the athlete individually.
3. Stored in-app conversations, messages and the related provider state may be
   deleted (named data-preservation exception, like #3760). Nightly backups
   follow their normal rotation.
4. Hard acceptance criterion (comments on #4403 and #4404, and the orchestrator
   on 2026-11-30): the app does **everything** without any Coach. No function
   is reachable only through MCP. Every Coach or MCP tool that reads or writes
   athlete data maps to a UI path, including approvals, plan adaptation,
   syncs, bulk plan changes, archive and restore, body entries, nutrition and
   analysis facts. The deterministic facts the Coach used to explain (zone
   minutes, drift, comparisons, fuelling, plan checks, energy) are visible in
   the UI. A parity check fails when a new MCP tool has no UI counterpart.
   Dropping a function is the athlete's decision only.

Inspected revision: `develop` at 47c9f831afc, plus the open MCP slice 2
(#4397, `feat/mcp-slice-2-write`), which adds `backend/coach/mcp_writes.py`,
the MCP authority in `write_gate.py`, `command_step` extracted from
`structured_tool_round.py`, and MCP turns as `coach_commands` rows
`mcp:<uuid>`. The removal map below is re-checked against `develop` after
#4397 merges (task 1.1); no code of this change starts before that.

Method: a static import graph of `backend/` and `server.py` (AST, every
`import`/`from` edge), the transitive closure from `backend/coach/mcp_*` and
`backend/http_api/mcp.py`, shortest import paths to every removed module, and a
caller search per symbol. Graphify was current (SessionStart hook) and was used
for the caller maps; every edge below was verified in source.

## Goals / Non-Goals

**Goals:** remove every in-app model path; keep the MCP core intact and
single-sourced; close every Coach-only gap in the UI; delete the retired
conversation data once, also on a restored older backup; keep the
data-preservation, session, CSRF, redaction and secret rules unchanged.

**Non-Goals:** new MCP tools or scopes (#4401, #4402 stay their own issues);
scheduled MCP-client routines (epic phase 3); dropping the `messages` table
(see D3); changing any guard of the write gate.

## Decisions

### D1 What stays: the MCP core, moved out of the turn machinery

The MCP surface keeps using the Coach's tool specs, schemas, handlers, write
gate, receipts, undo and change history. Today it reaches removed code through
three symbols and one wiring path; each moves to a module that stays, with no
new module and no content change:

| MCP dependency today | Removed module | Becomes |
| --- | --- | --- |
| `mcp_surface` ← `dialogue.INSTRUCTIONS` | `dialogue.py` read service, conversation | constant moves into `prompt.py` next to `COACH_PROMPT` |
| `mcp_surface` ← `auto_turns.MORNING_MESSAGE` | `auto_turns.py` | constant moves into `playbooks.py` |
| `mcp_writes` → `tool_preparation` → `dialogue_action` ← `dialogue.validate_request` | `dialogue.py` → `conversation.py` → `openai_requests` | import from `authorization.py`, where it is defined |
| `mcp_writes` → `tool_failures` ← `turn_failures.coach_error_metadata` | `turn_failures.py` (provider error texts, usage) | function moves into `tool_failures.py` |
| `mcp_writes` → `turn_write_gate` ← `model_seam` (impact classifier) | `model_seam.py` | classifier removed; MCP turns run under `MCP_AUTHORITY` (no classifier, #4397); guards unchanged |
| `mcp_writes` ← `structured_tool_round.command_step` | `structured_tool_round.py` (model loop, job store) | function moves into `tool_call_metadata.py` |
| `read_coach_context` → `context.py` ← `conversation.CoachMessageService` | `conversation.py` | only the context preview used it; preview class goes (G16) |
| `read_training_state` → `planning/wiring.py` ← `dialogue_read_service().artifact_refs` | `dialogue.py` read service | function over `coach_store.draft_artifact_refs` |

`prompt.py` itself has no dependencies and stays; its in-app-only passages
(composer, attachments, quick actions, clarify/cancel tools), which `MCP_NOTE`
overrides today, are cut.

The closure from the MCP entry points reaches 302 modules today; after the
cut it reaches no module under `backend/providers/` that names OpenAI or
Anthropic, and no conversation, job, stream or attachment module. A new
architecture test asserts exactly that (task 2.6, emptied in PR 3).

The context builder (`context.py`, `context_selection.py`) is the MCP context
source behind `read_coach_context`; its source labels, untrusted-data marking
and per-task budgets stay, and the budget tests run on the MCP result (D5).

The Coach tool specs without an MCP scope stay as specs and handlers: their
HTTP use cases serve the UI already, and #4402 may offer them over MCP later.
Only `clarify_coach_request` and `cancel_coach_request` (dialogue mechanics)
are removed.

### D2 Removal map per module and file

See "Removal map" below. Verdicts: **GO** (file deleted), **TRIM** (named
symbols removed), **STAY**.

### D3 Data deletion: a one-time removal stage, no schema change (recommended)

Two options were weighed:

| | A: row-deleting removal stage (recommended) | B: drop tables (schema v35) |
| --- | --- | --- |
| Mechanism | A once-per-version stage of the canonical backfill worker, like `ProfileWeeklyPlanRemoval` (#1850): one transaction, a kv state row with counts only | A versioned step in `migrations.py` (`DROP TABLE messages`, `coach_action_proposals`), new frozen v34 digest, current DDL without the tables |
| Deletes | all `messages` rows; `coach_action_proposals` rows; kv keys `openai_conversation_id`, `chat_generation`, `last_chat_reset_at`, `coach_pending_request`, `last_coach_ai_provider`, `openai_usage`, `openai_status`, `openai_rate_limits`, `anthropic_usage`, `anthropic_status`, `claude_models`, `selected_model_*`, `selected_thinking_level*`, `selected_service_tier`, `coach_automatic_*`, `morning_checkin_*`; the OpenAI and Anthropic fields of `provider_credentials`; in every non-`mcp:` `coach_commands` receipt the provider and dialogue fields (`openai_response_id`, `response_input`, `previous_response_id`, `pending_tool_outputs`, message text, context, model, thinking level, provider), keeping an allowlist of the fields change history and turn undo read; `conversation_id` of `coach_commands` and `coach_plan_artifacts` set to NULL; queued or running in-app jobs ended as cancelled | the same rows, plus the two tables themselves |
| Restore of an older backup | The restored backup has no completed state row, so the stage runs on it after promotion (the #1850 precedent) | The restore upgrades v34 to v35 and drops the tables |
| Release rollback | An older 2.2.x release still opens the database (schema 34, empty tables) | An older release refuses the v35 database; rollback means restoring the pre-migration copy and losing every change since |
| Evidence and gates | Stage tests: populated v34 fixture (messages, keys, proposals, in-app and `mcp:` receipts), rollback on a forced failure, same-build restart with zero writes, restore of an older backup, diagnostics counts | The full AGENTS.md schema contract: populated upgrade from the frozen v26 baseline, rollback on failure, same-build restart, Fable review, backup gate and release freeze |
| Cost | A dead, empty `messages` table stays in the DDL | One more schema step and digest |

**Recommendation: A.** It deletes the same athlete-visible data, keeps the
release reversible while the athlete gets used to MCP-only coaching, and needs
no schema gate. The empty `messages` and `coach_action_proposals` tables are
dropped by the next schema change that is needed anyway (follow-up issue,
not this change).

Risks of A and their handling:
- *A crash between deletes* is impossible to observe: one transaction, rolled
  back on any error, state `failed`, retried on the next start.
- *Receipts lose undo data*: the allowlist is derived from
  `turn_undo.py`/`change_receipts.py` reads and tested by undoing a pre-removal
  turn after the stage.
- *Backups*: the nightly copies (7) still hold conversations until they
  rotate out, about a week after the release; the newest pre-migration copy
  (the v33→v34 upgrade of 2.2.28) holds them until the next schema migration
  replaces it. Both follow their normal rotation (decision 3); the docs say so.
- *Restore of an older backup*: validation is unchanged (it accepts v34 and
  older supported shapes); the stage then deletes the conversations again.
  The restore result shows the stage as pending until it ran.
- *Export*: `messages.jsonl` leaves the privacy export; the export-coverage
  guard (`tests/test_data_safety_coverage.py`) moves the table to "retired,
  empty".
- *Purge*: the confirmed local purge already deletes every row; no change.

Docs: `docs/schema-history.md` gets one sentence (no new schema; the stage and
its exception), `docs/kv-catalogue.md` is regenerated (the retired keys vanish
from the scan, the stage's state key appears), `docs/operations.md` names the
backup rotation consequence.

### D4 Coach-only functions: inventory and UI paths

Sources: `docs/ui-coach-parity.md`, `backend/coach/tool_specs.py`,
`openspec/COACH_TOOLS.md`, the read tools' computed fields, every `askCoach`
caller in `public/`. Each gap has a proposed UI path and a mockup (M-numbers,
rendered from the app's own CSS and components on the demo fixture, see
"Mockups"). Where dropping looks reasonable, the row says so; **the athlete
decides every drop**.

| # | Function | Today | Proposed UI path | Mockup | Drop candidate? |
| --- | --- | --- | --- | --- | --- |
| G1 | Archive and restore a dated planned unit (#4307) | Coach only (`apply_training_patch` `archive`/`restore`); `POST /api/planned-units/{id}/archive` has no caller; no restore route; no list | Bibliothek › Archiviert gains a "Geplante Einheiten" section with the library's own archived card ("Wiederherstellen", final "Löschen"); new `GET /api/planned-units?archived=1` and `POST /api/planned-units/{id}/restore` over the existing `set_archived` | M4 | Yes, option B: the athlete chose "only Löschen with Rückgängig" for dated units (2026-11-27); then the archive route and the patch actions go, and restore of a deleted unit stays in Verlauf "Rückgängig". Diagnostics count archived planned units first (counts only) |
| G2 | Session findings (`session_report`: ~30 checks with verdict, lead, unknowns; comparable sessions; pace at heart rate; heart-rate cap execution; strength vs plan; strength before; weather gap) | Coach/MCP only | Session details gain "Befunde" in `activity-analysis.js` (the `activity-adherence` list pattern, lead checks first, unknowns with their reason); `/api/activities/{id}` adds `session_report` | M5 | No |
| G3 | Fuelling of a performed session (intake vs advice) and energy before | Route exists (`GET /api/nutrition/session-fuelling?session_id=`), UI calls it only for upcoming units | The session card's `planned-fuelling` section also for performed sessions; energy before is a Befunde row | M5 | No |
| G4 | Plan-check notes after a UI write | Routes return `plan_check_notes`; only `coach.js` renders them | `appendPlanNotes` moves to a shared script; every planning receipt shows the notes under its "Rückgängig" line | M5 | No |
| G5 | Standing plan findings (load spikes, back-to-back hard days, missing taper or lighter week, intensity distribution, leg-strength checks, calendar load) | Coach only | Kalender week card "Plan-Prüfung" tiles from a new read route over `PlanGuardService.findings()` | M5 | No |
| G6 | Block and progress review (compliance, distribution vs model, key sessions, mean-max change, equal effort) | Coach only | Analyse "Rückblick" with period chips 4/8/12 weeks and "Seit Test", tiles from a new route over `report.block_review`/`progress` | M6 | No |
| G7 | Pace at heart rate trend | Served by `/api/analysis/trends`, not rendered | Analyse › Laufen chart beside "Wiederkehrende Einheiten" | M6 | No |
| G8 | Check-in tag impact and sleep timing variability | Coach only | Analyse › Erholung "Einflüsse" tiles | M6 | Possible: descriptive only |
| G9 | Free Garmin exercise choice ("Andere…") | Coach only (prefilled prompt) | Input with the Garmin catalogue as suggestions plus "Zuordnen" next to the chips; the route already accepts any name | M5 | No |
| G10 | A fresh adaptive replan preview on request | Only sync jobs create previews; "Coach fragen" asks for one | "Neu prüfen" on the Plananpassung card and "Plan prüfen" when none is open, over `adaptive_preview_service.preview()` | M5 | No |
| G11 | Planning brief (weeks per sport, longest sessions, last tests, complaints, busy calendar) | Coach only | Kalender › Pläne "Planungsgrundlage" above "+ Plan" | M6 | Possible once G5 and G6 exist |
| G12 | Web search for missing product values | Coach only, needs a model; no route | none | — | **Recommended drop** (no model remains); Produkte keeps manual edit and the database re-check; an MCP client searches the web itself and calls `fill_nutrition_product_gaps` |
| G13 | Label photo ("Nährwerttabelle fotografieren") | UI, needs a model (`photo.py` via `model_seam`) | Option A: keep one key-gated provider call for this feature only (keeps a provider client, a key field, error mapping); option B: drop the button, keep barcode, manual entry and database lookup | M7 | **Recommended drop (B)**: keeping it keeps most of the provider stack; this is the athlete's call |
| G14 | Calendar conflict "Mit Coach besprechen" | Prefilled prompt | The hint keeps its text; its action becomes the card's own "Verschieben" | M3 | No |
| G15 | "Mit Coach besprechen" on planned and performed units, "Kraftstruktur", pause-day "Rückkehr planen", "In Coach-Nachricht einfügen", quick actions | Prefilled prompts | Removed; their facts are G2–G11, editing stays in the unit editor | M1 | — |
| G16 | Chat context preview | Mehr › Coach & Modell | Moves to Anbindungen › MCP as "Kontext-Vorschau" (it shows what an MCP client reads) | M2 | Possible |
| G17 | Turn-level undo of a Coach turn | Chat receipt | Pre-removal in-app turns: Verlauf per-change undo; MCP turns: "Änderungen über MCP" (#4397) | — | — |
| G18 | Analyse an uploaded GPX/FIT/image in chat | Chat only, transient, nothing stored | none | — | **Drop** (nothing is stored; the MCP client can read files) |
| G19 | Automatic morning check-in, automatic session analysis, Coach answer push | Coach | none (decision 1); the push suppression in `backend/push/checks.py:231-260` goes, so "Morgenwerte" and "Neue Einheit" are sent at once | — | Decided |
| G20 | Navigation and Mehr | Coach tab first and default route; Mehr › Coach & Modell; OpenAI and Claude cards | Four tabs, Kalender default (`#coach` links redirect to `#plan/overview`); Mehr without "Coach & Modell"; Anbindungen without the two model cards | M1, M2 | — |

Already "both" and staying so: every other row of `docs/ui-coach-parity.md`,
including approvals (`Übernehmen`), plan replacement and adaptation, syncs,
bulk equipment rule apply, product cleanup, body entries and nutrition. Two
matrix rows are corrected: `search_web_for_product_values` is not "both" (G12),
and `preview_adaptive_replan` is only partly (G10).

**Parity check (hard criterion).** `tests/test_api_routes_doc.py` changes so
that:
- the matrix's Coach column becomes "MCP" and lists every tool in
  `MCP_SCOPES` plus every tool spec without a scope that stays;
- `Coach only` and `neither` are no longer accepted values: every row is
  `both`, `UI only` or `UI by rule`, and a function the athlete dropped has no
  row and no tool;
- every row's UI column names an existing route;
- two fact maps keep analysis facts visible: every check name that
  `session_report` can emit and every plan-check finding code has a German
  label in the UI's finding map (`public/activity-analysis.js`,
  `public/plan-views.js`), compared by a test against the backend registries.

A new MCP tool therefore fails CI until its UI row and route exist.

### D5 Docs, instructions and tests

**AGENTS.md** (word count measured by `instruction_words`, must not grow; it
is drafted against `develop` after #4397):
- Project scope: "…, and OpenAI Responses or the Claude API (Anthropic
  Messages), explicitly selected." → "…; coaching runs in the athlete's MCP
  client, not in the app."
- "Chat uses saved profile/…" → "The MCP context uses saved profile/…".
- "OpenAI Conversation state is dialogue continuity only." is cut; "from a
  Coach turn started by the athlete's own stored message, never from an
  unattended turn" → "from an MCP call under its credential's scope".
- "Preserve explicit model selection; … no cross-provider fallback. There is no
  in-app voice input…" → "The app calls no model provider; coaching runs only
  over MCP (#4404)."
- "Diagnostics may keep sanitized Coach request/response bodies" → "MCP request
  logs stay sanitized".
- The live eval's `--key-file` leaves the `.claude/settings.json` sentence and
  the tests line ("the one live model run").
- The named exception for the conversation deletion is added to the
  data-preservation paragraph (athlete 2026-11-30, #4404).

**README** (1605 words, must not grow): title and lead without model
selection; feature 1 becomes "Coaching over MCP with receipts and undo";
the `OPENAI_*`/`ANTHROPIC_*` rows and the two provider rows go; the setup line
drops "add the OpenAI key"; `DATA_RETENTION_DAYS` prunes snapshots and
receipts.

**docs/**: `coach.md` becomes the MCP context and tool reference;
`configuration.md`, `setup.md`, `operations.md`, `features.md`,
`api-routes.md` (generated), `kv-catalogue.md` (generated),
`view-catalogue.md`, `bootstrap-contract.md`, `provider-endpoints.md`,
`schema-history.md` (one sentence), `ui-coach-parity.md` (D4); deleted:
`coach-dialogue-evaluation.md`, `openai-decisions-coach-routing-idea.md`,
`openai-decisions-coach-routing-plan.md`. `openspec/config.yaml` context drops
"and OpenAI Responses".

**Tests**: the tests of removed modules go with them (list in the removal
map); `tests/coach_live_eval.py`, its cases file and `tests/test_coach_live_eval.py`
go, and so does the live-eval rule in `scripts/hooks/guard_private_paths.py`.
The context tests that guard what MCP serves stay and switch their entry point
to `read_coach_context` over the MCP surface:
`test_coach_context_budget.py`, `test_coach_context_selection.py`,
`test_coach_context_reduction.py`, `test_coach_context_scenarios.py`,
`test_characterization_coach_context.py`, `test_coach_domain_sections.py`,
`test_coach_training_context.py`, `test_coach_library_context.py`,
`test_coach_intervals_context.py`, `test_coach_structured_context.py`. Browser
specs of the chat go; the UI walk, the contrast sweep and the view catalogue
lose the Coach route. No guard is relaxed: each removed test guards only a
removed feature, and the PR lists each with that feature.

## Removal map

Line counts are `wc -l` at the inspected revision. GO totals: `backend/coach`
about 7 100, `backend/providers` about 4 100, `backend/http_api` about 750,
`public/coach.js` 2 505, whole test files about 22 200; plus trims (about 230
CSS rule lines, parts of `index.html`, `views.js`, `state.js`, `auth.js`,
`server.py` and about 20 mixed test files).

### Shared dependencies of the MCP code on removed code

Each must be cut before its target goes (PR 3 does the moves first):

1. `mcp_surface.py:19` → `dialogue.INSTRUCTIONS`; `dialogue.py:18` imports
   `conversation.CoachMessageService`, which imports `openai_requests`. Move the
   constant to `prompt.py` (D1).
2. `mcp_surface.py:21` → `auto_turns.MORNING_MESSAGE` (pulls `job_submission`,
   `attachments`, `streams`, push, settings). Move to `playbooks.py`.
3. `tool_preparation.py:7` (used by `mcp_writes`) → `dialogue_action` →
   `dialogue.validate_request` → `conversation` → `openai_requests`. Import
   `validate_request` from `authorization.py`, where it is defined.
4. `tool_failures.py:10` (used by `mcp_writes`) →
   `turn_failures.coach_error_metadata`; `turn_failures` imports Claude and
   OpenAI error texts and `providers.state.turn_usage`. Move the function
   (`turn_failures.py:59-82`) into `tool_failures.py`.
5. `turn_write_gate.py:31` (used by `mcp_writes`) → `model_seam`, only for
   `build_impact_classifier`; `tool_wiring.py:285-293` builds it from the
   conversation transport. Remove both; MCP turns run under `MCP_AUTHORITY`,
   which has no classifier (#4397). The write gate's guards are unchanged; the
   classifier pieces of `write_gate.py` (`CLASSIFIER_INSTRUCTIONS`,
   `CLASSIFIER_SCHEMA`, `classifier_input`, `parse_verdict`) become dead and go.
6. `mcp_writes.py` → `structured_tool_round.command_step`
   (`structured_tool_round` imports `model_seam`, `job_store`,
   `structured_response`, `response_transport`, `tool_round_journal`). Move
   `command_step` (it needs `record_count`, `record_ids`, `TOOL_DOMAIN`) into
   `tool_call_metadata.py`; the rest of the file goes.
7. `context.py:45` → `conversation.CoachMessageService`, only for
   `CoachContextPreviewService`. The preview moves to the MCP card (G16) over
   `read_coach_context`, or goes; the class goes either way.
8. `planning/wiring.py:228` (`read_training_state`) →
   `dialogue_read_service().artifact_refs`. Rehome it as a function over
   `coach_store.draft_artifact_refs`.

Also reaching removed state, kept with a change:
- `adaptive_apply.py:80-85`, `dialogue_plan_scope.py:72`, `dialogue_action.py:108-110`
  read the `messages` table to tie an approval or plan scope to the athlete's
  own message. With no chat these reads return nothing; their tools are not
  MCP-offered today, and #4402 defines their MCP authority. PR 3 removes the
  message reads and keeps the tools' server-side guards (they fail closed
  without an athlete message, exactly as for an MCP call today).
- `tool_execution_service.py:122` writes `coach_pending_request`, used only by
  `clarify_coach_request`, which goes.
- `backup/restore.py`, `backup/wiring.py`, `sync/wiring.py:149` use the Coach
  job store to wait for a running turn; with no turns they drop that wait.

### backend/coach (80 files)

| File | Verdict | Notes |
| --- | --- | --- |
| `attachment_privacy.py` (223), `attachments.py` (494), `image_metadata.py` (150) | GO | `attachments.MAX_REQUEST_BYTES` leaves `http_api/wiring.py` |
| `auto_turns.py` (252), `morning.py` (114), `morning_completion.py` (61) | GO | after move 2; diagnostics sections `morning_checkin`, `coach_automatic_turns` go |
| `background_job.py` (328), `job_store.py` (232), `job_submission.py` (401), `job_worker.py` (132), `cancellation.py` (76) | GO | |
| `chat_turn.py` (274), `conversation.py` (388), `conversation_gate.py` (65), `conversation_recovery.py` (98) | GO | |
| `constants.py` (8) | GO | |
| `final_receipt.py` (150), `receipt_compaction.py` (105), `receipt_reads.py` (116) | GO | `monthly_turn_usage` leaves bootstrap |
| `proposal_execution.py` (294), `proposal_read.py` (118) | GO | chat confirmation cards |
| `request_payload.py` (303), `response_retry.py` (88), `response_transport.py` (43), `streams.py` (147), `structured_response.py` (173), `structured_turn.py` (303), `tool_round_journal.py` (70), `turn_opening.py` (88), `turn_outcome.py` (600), `turn_wiring.py` (282) | GO | |
| `turn_failures.py` (387) | GO | after move 4 |
| `structured_tool_round.py` (562) | GO | after move 6 |
| `clarification.py` | GO | with `clarify_coach_request`/`cancel_coach_request` and `coach_pending_request` |
| `context.py` | TRIM | `CoachContextPreviewService`, `CoachContextPreviewLimits`, quick-actions state; the rest is the MCP context source |
| `context_selection.py` | TRIM | `compact_coach_dialogue`, `is_bare_follow_up` |
| `dialogue.py` | TRIM | `INSTRUCTIONS` moves (D1), `artifact_refs` moves (move 8); the read service and message import go; the tool re-exports stay or move to `tool_schemas.py` |
| `dialogue_action.py`, `dialogue_plan_scope.py`, `adaptive_apply.py` | TRIM | message reads (above) |
| `limits.py` | TRIM | keep `COACH_TRAINING_CHANGE_LIMIT`; output-token and horizon limits go |
| `mcp_surface.py` | TRIM | imports only; `MCP_NOTE` loses the clarify/cancel sentence |
| `prompt.py` | TRIM | gains `INSTRUCTIONS`; in-app-only passages go |
| `playbooks.py` | TRIM | gains `MORNING_MESSAGE` |
| `tool_failures.py` | TRIM | gains `coach_error_metadata` |
| `tool_call_metadata.py` | TRIM | gains `command_step` |
| `tool_execution_service.py` | TRIM | clarification and pending-request paths |
| `tool_wiring.py` | TRIM | round service and `classifier()`; `mcp_writes()` stays |
| `turn_write_gate.py`, `write_gate.py` | TRIM | model classifier only (move 5); every guard stays |
| `wiring.py` | TRIM | conversation, quick actions, morning, request payload, preview, proposal read/confirm/execute builders |
| `proposal_creation.py` | STAY | remote-write cards are reached only by tools MCP does not offer; trimmed with #4402 |
| all other files (`activity_read_tools`, `athlete_record_tools`, `authorization`, `capabilities`, `change_receipts`, `library_plan_tools`, `mcp_credentials`, `mcp_writes`, `outcomes`, `plan_artifact_tools`, `planning_*_tools`, `profile_update`, `proposal_models`, `proposal_validation`, `read_tools`, `service`, `session_checks`, `sync_tools`, `tool_dispatch`, `tool_preparation`, `tool_registry`, `tool_replay`, `tool_schemas`, `tool_specs`, `training_patch`, `training_template_tools`, `turn_undo`) | STAY | MCP core |

### backend/providers

| File | Verdict |
| --- | --- |
| `openai_requests.py` (322), `openai_stream.py` (781), `openai_events.py` (276), `openai_responses.py` (246), `openai_responses_adapter.py` (246), `openai_errors.py` (305), `openai_error_classifier.py` (65), `claude_requests.py` (405), `claude_messages_adapter.py` (476), `claude_models.py` (199), `model_wiring.py` (200), `state.py` (348), `usage.py` (130), `error_texts.py` (28) | GO |
| `model_seam.py` (72) | GO, or STAY with one adapter if the athlete keeps the label photo (G13 option A) |
| `connection_check_probes.py` | TRIM `openai()`, `anthropic()` probes |
| `transport_wiring.py`, `http.py` | TRIM the OpenAI error classifier and capture branch; secret redaction stays |

### backend/http_api

| File | Verdict |
| --- | --- |
| `chat_cancel_post.py`, `chat_page.py`, `chat_post.py`, `chat_stream.py`, `coach_get.py`, `coach_actions_post.py`, `settings_put.py` | GO |
| `bootstrap_state.py` | TRIM messages, usage, model, tier, thinking level, quick actions, morning, provider summaries, `configured.openai/anthropic/coach` |
| `athlete_get.py` | TRIM `/api/context-preview` (or keep it for G16) |
| `wiring.py` | TRIM chat, coach, settings routes and transport fields; `_mcp_routes` and the turn-undo service stay |
| `credentials_put.py`, `diagnostics_get.py`, `provider_connections.py`, `privacy_get.py` | TRIM docstrings and fields |
| `history_undo_post.py`, `mcp.py`, `handler.py`, `route_table.py`, state events | STAY (`undo-turn` serves MCP turns) |
| `nutrition.py` | TRIM `products/extract` if G13 drops |

### Cross-cutting backend

| File | Verdict / symbols |
| --- | --- |
| `server.py` | TRIM: Coach conversation, turns, jobs, worker start/stop, chat repository, model transport, `openai_client`, `cancel_coach_turns`, settings `claude_models`, probe defaults, `chat_page_max`; keeps tool contracts, context, read/planning/command tools, dispatch, `mcp_writes` wiring |
| `backend/settings.py` | TRIM model, thinking, tier and automatic-turn options and methods; probably empty afterwards except what G13 option A needs |
| `backend/config.py`, `backend/provider_credentials.py`, `backend/errors.py`, `backend/observability.py` | TRIM OpenAI/Anthropic settings, credential fields, error mappings and codes; key redaction stays |
| `backend/app/context.py` | TRIM `model_transport`, `provider_state`, Coach jobs, conversation, turns |
| `backend/privacy.py` | TRIM the remote OpenAI conversation delete and preview text; local scopes lose `messages` |
| `backend/backup/restore.py`, `backup/wiring.py` | TRIM Coach job waits and cancels |
| `backend/backup/export.py` | TRIM `messages.jsonl`; `coach_commands` export stays |
| `backend/db/coach_store.py` | TRIM message, attachment, conversation, claim/resume and usage queries; command and receipt queries stay |
| `backend/db/repositories.py` | TRIM `ChatRepository`, `_MESSAGE_COLUMNS`, the `message` state counter |
| `backend/diagnostics/report.py`, `history.py`, `wiring.py` | TRIM provider, model, morning and automatic-turn sections; `coach_commands` (MCP turns) and context size stay |
| `backend/planning/wiring.py`, `backend/sync/wiring.py`, `backend/sync/scheduler_wiring.py` | TRIM move 8, the job-store wait, the automatic-turn check |
| `backend/push/events.py`, `service.py`, `checks.py` | TRIM `coach_answer` and the automatic-turn suppression |
| `backend/nutrition/web_search.py`, `catalog.search_web_values` | GO with G12 |
| `backend/nutrition/photo.py`, `nutrition/wiring.py` | GO or STAY with G13 |

### Frontend

| File | Verdict / symbols |
| --- | --- |
| `public/coach.js` (2 505) | GO after moving `loadInitialState`, `messageActionButton`, `appendHistoryPageButton`, `changesLine`, `undoCoachTurn`, `appendPlanNotes`/`groupPlanNotes` to `shared.js` |
| `index.html` | TRIM `#chatPanel`, Coach nav item and Alt+1 text, `#coachAutomaticTurns`, the OpenAI and Claude cards, the Mehr › Coach & Modell sections, the `coach.js` script, "In Coach-Nachricht einfügen"; title "Pacecraft" |
| `styles.css` | TRIM chat, message, composer, quick-message, usage and model rules (~230 lines); nav grid 4 columns |
| `app.js`, `navigation.js`, `views.js`, `state.js`, `auth.js`, `shared.js`, `state-loader.js`, `sync-status.js`, `notifications.js`, `api.js`, `settings.js`, `provider-connections.js`, `nutrition.js`, `plan-views.js` | TRIM Coach state, chat cache, model views, notices, `askCoach` callers, `#coach` default route (→ `plan/overview`), Coach event, automatic-turn settings |
| `service-worker.js` | TRIM `/coach.js` precache and the `coach_answer` silence |

### Tests, scripts, CI

- **Delete** with their modules: `coach_live_eval.py`, `coach_eval_cases.json`,
  `test_coach_live_eval.py`, `test_claude_provider.py` (+ fixture),
  `test_provider_openai.py`, `test_openai_provider.py`, `test_provider_state.py`,
  `test_provider_usage.py`, `test_model_transport_wiring.py`, and the chat,
  job, turn, stream, attachment, proposal-card, quick-action, preview and
  conversation tests (`test_coach_attachment*`, `test_coach_auto_turns`,
  `test_coach_background_job`, `test_coach_cancellation`, `test_coach_chat_turn`,
  `test_coach_command_receipts`, `test_coach_conversation_*`,
  `test_coach_final_receipt`, `test_coach_job_*`, `test_coach_language_recovery`,
  `test_coach_manual_morning`, `test_coach_message_service`,
  `test_coach_morning_completion`, `test_coach_proposal_confirmation`,
  `test_coach_proposal_execution`, `test_coach_proposal_read_service`,
  `test_coach_receipt_compaction`, `test_coach_request_payload`,
  `test_coach_response_*`, `test_coach_streams`, `test_coach_structured_response`,
  `test_coach_structured_turn`, `test_coach_tool_round_journal`,
  `test_coach_turn_opening`, `test_coach_turn_outcome`,
  `test_coach_context_preview`, `test_coach_quick_actions`,
  `test_nutrition_web_search`, `test_http_chat_*`, `test_http_coach_*`,
  `test_http_settings_put_routes`), and eleven `coach-*.test.cjs` browser
  specs. `command_step` cases move from `test_coach_structured_tool_round.py`,
  the `artifact_refs` case from `test_coach_dialogue_read.py`, and the undo
  cases from `coach-turn-undo.test.cjs` to the MCP card.
- **Trim** about 40 mixed files (support, server composition, write gate,
  push, diagnostics, settings, config, credentials, privacy, backup, guards and
  registries such as `architecture_registry.py`, `provider_coupling.py`,
  `quality_baseline.json`) — each removal names the removed feature it
  guarded.
- **Move to MCP context tests**: `test_coach_context_budget.py`,
  `test_coach_training_context.py`, `test_coach_context_reduction.py` (drop its
  `ModelTurn`), `test_characterization_coach_context.py`,
  `test_coach_domain_sections.py`, `test_coach_structured_context.py`,
  `test_personal_recovery_coach_cases.py`, `test_coach_context_scenarios.py`.
- `scripts/hooks/guard_private_paths.py` loses the live-eval rule (and its
  test case); `scripts/run_browser_tests.py` loses `FAKE_OPENAI_KEY`;
  `.env.example` loses the five model variables; `.claude/settings.json`
  loses the live-eval key-file allowance. No workflow, Dockerfile or
  dependency change: both clients are stdlib HTTP.

## Mockups

Rendered from the demo fixture (`scripts/demo-container.ps1`,
`scripts/mockup_capture.mjs`) with the app's own CSS, components and helpers
(`h`, `analysisChart`, `archivedLibraryCard`, `.activity-adherence`,
`.week-review-tile`, `.library-card`, `.planned-conflict`, `.chip-group`) on
synthetic values. They are attached to the PR for the athlete, not tracked:

- M1 navigation with four tabs, Kalender active
- M2 Mehr without "Coach & Modell"; Anbindungen without OpenAI and Claude
- M3 calendar conflict with "Verschieben"
- M4 Bibliothek › Archiviert with archived planned units (G1, option A)
- M5 Kalender: Befunde, performed-session fuelling, receipt with plan notes,
  Plan-Prüfung, Neu prüfen / Plan prüfen, free Garmin exercise (G2–G5, G9, G10)
- M6 Analyse: Rückblick, pace at heart rate, Erholung · Einflüsse,
  Planungsgrundlage (G6–G8, G11)
- M7 Produkte without the label photo (G13, option B)

## Risks / Trade-offs

- [The athlete loses the model's verdict in the app] → decided (#4404); the
  facts behind it become visible (G2–G11), and MCP provides the verdict.
- [Large deletion PRs hide a regression] → five slices, each green alone; the
  MCP tests and the new architecture test run in every slice.
- [Hidden shared dependency] → the import-graph test of task 2.6 fails on any
  edge from the MCP closure to a removed module.
- [#4397 changes the same files] → no code before it merges; the map is
  re-derived on that revision.
- [Old bookmarks and push links to `#coach`] → the router maps `#coach` and
  `#more/coach` to `#plan/overview` and `#more/connections`.
- [Environment variables left in `.env`] → ignored; startup logs one
  content-free notice that `OPENAI_*`/`ANTHROPIC_*` are no longer used.

## Migration Plan

Order (sizes are production/test lines removed, approximate):

1. **PR 1 – UI paths** (G1 as decided, G2–G11, G14, G16, parity test). Adds
   routes and UI, removes nothing. About +900/+700. Needs the athlete's
   decisions on G1, G8, G11, G12, G13, G16 and the mockups.
2. **PR 2 – automations, push and chat UI** (G15, G18–G20): Coach tab,
   composer, `coach.js`, quick actions, `askCoach` callers, auto turns,
   morning turn, Coach answer push and its suppression, chat routes,
   `/api/coach/*`, action proposals. About −9 000/−12 000.
3. **PR 3 – providers, settings and the turn machinery**: provider clients,
   model selection, usage, credential fields, diagnostics provider part,
   conversation, jobs, streams, attachments, the response loop of
   `structured_tool_round.py`, live eval; the constants of D1 move. About
   −11 000/−14 000.
4. **PR 4 – data removal stage** (D3) with its evidence tests and docs.
   About +250/+400.
5. **PR 5 – docs and instructions** (D5), archiving this change. Word counts
   not grown.

PR 2 and 3 may each split once more if a slice exceeds the review limit;
every slice keeps CI green and the MCP surface working. Rollback: each PR is a
plain revert; PR 4 changes no schema, so an older release still opens the
database.

## Open Questions

For the athlete (content and visual, with the mockups):
- G1 archive/restore of planned units: option A (M4) or drop?
- G12 web search for product values: drop?
- G13 label photo: keep with a single key-gated model call, or drop (M7)?
- G8 tag impact and sleep timing, G11 planning brief, G16 context preview:
  build or drop?
