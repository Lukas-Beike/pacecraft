## Context

Epic #4403 (rewritten 2026-11-30 after a Fable concept review and new athlete
answers; binding) delivers #4404 in steps:

| Phase | What | Change |
| --- | --- | --- |
| 1 | Switch the in-app Coach **off**, reversibly by configuration, right after #4397 | done: #4413 (2.2.48) |
| 2, 3 | Context packs (#4401), the full MCP credential (#4402, #4432), since #4530 the level "Schreibend" beside "Lesend" | done |
| 4 | **UI parity**: every Coach-only function gets a UI path or the athlete drops it; generative functions inventoried; parity check re-keyed to the MCP surface | this design, D3; in progress |
| 5 | Use period with the Coach off but restorable | — |
| 6 | **Remove code**: chat UI, worker, providers and settings, live eval; write gate simplified to one authority model; AGENTS.md and README rewrite; unattended-runs rule | this design, D1, D2, D5 |
| 7 | **Delete data** in its own release with full baseline evidence and a Fable review; no export | this design, D4 |

Athlete decisions in force:
- the automations are dropped without replacement;
- Coach-only functions get UI paths, and dropping one is the athlete's
  decision;
- conversations are deleted without an export, as the last step;
- the full MCP level stands permanently; since #4530 (athlete, 2026-12-04)
  there are two levels, "Lesend" and "Schreibend" (the former Vollzugriff).

Hard acceptance criterion (#4403, #4404 comment, orchestrator): the app does
**everything** without any Coach.
- No function is reachable only through MCP.
- Every Coach or MCP tool that reads or writes athlete data maps to a UI path:
  approvals, plan adaptation, syncs, bulk plan changes, archive and restore,
  body entries, nutrition and analysis facts.
- The deterministic facts the Coach used to explain are visible in the UI.

Inspected revision: `develop` at 47c9f831afc plus #4397. Re-checked on
2026-12-05 against `develop` at 8e42e9f1 (D2 levels, D3 status, G21); the
removal map's line counts are from the first revision, and each phase 6 PR
re-derives them.

Method:
- an AST import graph of `backend/` and `server.py`;
- the transitive closure from `backend/coach/mcp_*` and
  `backend/http_api/mcp.py` (302 modules today);
- the shortest paths to every removed module;
- a caller search per symbol. Graphify was current, and every edge was
  verified in source.

Each phase re-derives its part on the then-current `develop`.

## Goals / Non-Goals

**Goals:**
- Close every Coach-only gap in the UI (phase 4).
- Remove the in-app model path without touching the MCP core (phase 6).
- Delete the retired conversation data once, also on a restored older backup
  (phase 7).

**Non-Goals:**
- The switch-off itself (its own change).
- New MCP tools or scopes (#4401, #4402).
- Scheduled MCP-client routines.

## Decisions

### D1 What stays in phase 6: the MCP core, cut free of the turn machinery

The MCP surface keeps these parts of the Coach:
- tool specs, schemas and handlers;
- the write gate, receipts, undo and change history;
- playbooks and prompts;
- the context builder, as the MCP context source, with its source labels,
  untrusted-data marking and per-task budgets.

Today the MCP code reaches removed code in at least eleven places (the first
eight by the shortest-path method, three more found by the 2026-12-05 review).
Each is cut by moving one constant or function into a module that stays, or
by trimming an import, with no new module and no content change:

| MCP dependency today | Removed module | Becomes |
| --- | --- | --- |
| `mcp_surface` ← `dialogue.INSTRUCTIONS` | `dialogue.py` read service, `conversation.py` | constant moves into `prompt.py` next to `COACH_PROMPT` |
| `mcp_surface` ← `auto_turns.MORNING_MESSAGE` | `auto_turns.py` | constant moves into `playbooks.py` |
| `mcp_writes` → `tool_preparation` → `dialogue_action` ← `dialogue.validate_request` | `dialogue.py` → `conversation.py` → `openai_requests` | import from `authorization.py`, where it is defined |
| `mcp_writes` → `tool_failures` ← `turn_failures.coach_error_metadata` | `turn_failures.py` (provider error texts, usage) | function moves into `tool_failures.py` |
| `mcp_writes` → `turn_write_gate` ← `model_seam` (impact classifier) | `model_seam.py` | classifier removed with D2's authority model |
| `mcp_writes` ← `structured_tool_round.command_step` | `structured_tool_round.py` (model loop, job store) | function moves into `tool_call_metadata.py` |
| `read_coach_context` → `context.py` ← `conversation.CoachMessageService` | `conversation.py` | only the context preview used it (G16) |
| `read_training_state` → `planning/wiring.py` ← `dialogue_read_service().artifact_refs` | `dialogue.py` read service | function over `coach_store.draft_artifact_refs`, rewritten to select drafts by status alone: today it lists a draft only when a `messages` row exists for its turn, so it already hides MCP-staged drafts and would fail once `messages` is dropped |
| `tool_execution_service` ← `clarification` | `clarification.py` | the clarification path goes with `clarify_coach_request` |
| `push/service` → `backend.settings` ← `providers.claude_models` | `claude_models.py` | `settings.py` loses its model options (D5 trims) |
| `read_tools` → `nutrition/catalog`, `nutrition/meal_library` ← `photo`, `web_search` ← `model_seam` | `model_seam.py`, `web_search.py`, `photo.py` | the model paths leave `catalog.py` and `meal_library.py` as G12 and G13 decide |

- The Coach tool specs without an MCP scope stay as specs and handlers while
  #4402 may offer them.
- `clarify_coach_request` and `cancel_coach_request` (dialogue mechanics) go.
- An architecture test asserts that the MCP closure reaches no removed
  module. It is added in phase 4 with an allowlist of today's offenders,
  computed by the test over the whole closure rather than one path per
  target, and phase 6 empties the allowlist.

### D2 Phase 6: one authority model in the write gate, and the unattended rule

Today `TurnAuthority` combines three things:
- **An athlete-message authority:** the turn was started by the athlete's own
  stored message, checked against the `messages` table by
  `dialogue_action.py`, `dialogue_plan_scope.py` and
  `adaptive_apply._require_next_message`.
- **A model impact classifier:** `turn_write_gate.build_impact_classifier`,
  `write_gate.CLASSIFIER_*`, `classifier_input`, `parse_verdict`.
- **The MCP authorities** `MCP_AUTHORITY` (#4397) and `MCP_FULL_AUTHORITY`
  (#4402); since #4530 only the full one writes, and a stored `read_write`
  credential reads only.

With no in-app turn left, the gate keeps one authority model: **the MCP
credential scope**, with the two levels of #4530.

| Level | Allows | Never |
| --- | --- | --- |
| Lesend (`read`) | reads | any write |
| Schreibend (`full`) | the write surface AGENTS.md names for MCP credentials: budgeted local writes, body push, thresholds and zones, planning bulk and whole plans, named preview approval, illness actions, bounded named syncs and the normal refresh, and only the #4432 deletes and archives, within persisted caps | every other delete or archive, conflict resolution, full resync, other syncs |

- The message reads and the classifier are removed.
- Every check keyed on "the athlete's words" that an MCP credential can
  still reach becomes an **unconditional denial** with its reason code and
  its test kept, never an allow. Today these are: the full resync
  (`write_gate.py` `full_resync_not_requested`; AGENTS.md lists it under
  "never"), the provider connection check (`no_athlete_message`), the
  `no_athlete_message` default, and the `remote_requested` and Garmin wording
  checks for tools outside `MCP_FULL_ALLOWED`. Phase 6 re-derives the list
  from every `athlete_started` and `resync_requests` read.
- Reads a Lesend credential does not get today (`get_sync_job`,
  `lookup_food`, `calculate_food_nutrition`) stay as they are.
- Receipts, undo, the plan guard, the illness block, the snapshots and the
  budgets are unchanged. UI writes keep their own confirmations.
- No guard is relaxed: each removed guard protects only an in-app turn that
  no longer exists, each wording guard MCP reaches becomes a denial, and each
  scope check is the `MCP_FULL_AUTHORITY` check of today, unchanged.
- Move 5 is split. The providers PR (task 3.2) cuts only the classifier's
  wiring and import: `build_impact_classifier` goes and no classifier is
  passed, which is fail-closed (with none, `_classifier_denial` confirms
  nothing, and MCP writes never use it). The gate PR (task 3.3) removes the
  classifier pieces of `write_gate.py` and lands the single authority model
  with the Fable security review.

**Unattended-runs rule** (AGENTS.md, phase 6):
- Scheduled MCP-client runs (morning check-in, session analysis) use a
  "Lesend" credential only.
- The server cannot see whether a call is scheduled, so this is a documented
  rule.
- The MCP card shows each credential's scope, and the docs name the rule
  beside the routine setup.

### D3 Phase 4: UI parity inventory

Each gap has a proposed UI path and a mockup (M-numbers), rendered from the
demo fixture with the app's own CSS, components and helpers. Where dropping
looks reasonable the row says so; **the athlete decides every drop**.

**Verified in code (orchestrator item 5):**
- **Remote-write and approval cards live only in the chat.**
  - `coach_action_proposals` (`undo_change`, `remote_coach_write`,
    `local_coach_write`) are created by `proposal_creation.py:249`.
  - They are shown and confirmed only by `public/coach.js:1198-1353`, over
    `POST /api/coach/actions/confirm`, `/cancel` and `/execute`. No other
    screen reads them.
  - Their functions have UI paths: the week sync and competition send buttons
    (named syncs), "Aus Garmin entfernen", the receipt "Rückgängig" and
    Verlauf.
  - The card itself is the gap: a remote write the Coach prepared can be
    confirmed only in the chat. MCP never creates cards.
- **Replan approval is not chat-only.** The stored preview shows on the
  Kalender card "Plananpassung", and "Übernehmen" calls
  `POST /api/planning/replan/apply` (`plan-views.js:1058`). Only asking for a
  fresh preview is chat-only (G10).
- **Approving a staged plan draft is chat-only.**
  - `stage_training_plan` writes `coach_plan_artifacts` with status `draft`,
    and only `commit_training_plan` (a Coach tool) commits it.
  - No HTTP route and no screen reads drafts (G21).
  - Plans the athlete creates in the UI ("+ Plan", "Zeitraum ersetzen") need
    no draft stage.
- **Analysis texts live only in the chat.**
  - The Coach's written session analyses, morning check-ins and plan
    explanations exist only as assistant rows in `messages`, not in feedback,
    receipts or reports.
  - They are invisible while the Coach is off, and phase 7 deletes them (no
    export, athlete decision).
  - The deterministic facts behind them are G2–G11.

| # | Function | Today | Proposed UI path | Mockup | Drop candidate? |
| --- | --- | --- | --- | --- | --- |
| G1 | Archive and restore a dated planned unit (#4307) | Coach only (`apply_training_patch` `archive`/`restore`); the archive route has no caller; no restore route, no list | Bibliothek › Archiviert gains "Geplante Einheiten" with the library's own archived card. New routes `GET /api/planned-units?archived=1` and `POST /api/planned-units/{id}/restore` over `set_archived` | M4 | Yes (option B). The athlete chose "only Löschen with Rückgängig" for dated units (2026-11-27). Then the archive route and patch actions go, and restoring a deleted unit stays in Verlauf. First, diagnostics count the archived planned units (counts only) |
| G2 | Session findings: `session_report` (~30 checks with verdict, lead, unknowns), comparable sessions, pace at heart rate, cap execution, strength vs plan, strength before, weather gap | Coach/MCP only | "Befunde" in the session details (`activity-analysis.js`): the `activity-adherence` list, lead checks first, unknowns with their reason. `/api/activities/{id}` adds `session_report` | M5 | No |
| G3 | Fuelling of a performed session (intake vs advice), energy before | the route exists but is unused for performed sessions | The session card's `planned-fuelling` also for performed sessions; energy before as a Befunde row | M5 | No |
| G4 | Plan-check notes after a UI write | **Done:** #4490, #4495, #4497 | `appendPlanNotes` moves to `shared.js`, and every planning receipt shows the notes | M5 | No |
| G5 | Standing plan findings (load spikes, back-to-back hard days, missing taper or lighter week, intensity distribution, leg-strength and calendar checks) | **Done:** #4498 | "Plan-Prüfung" tiles in the Kalender week, from a read route over `PlanGuardService.findings()` | M5 | No |
| G6 | Block and progress review | Coach only | Analyse "Rückblick" (4/8/12 weeks, "Seit Test") over `report.block_review`/`progress` | M6 | No |
| G7 | Pace-at-heart-rate trend | served by `/api/analysis/trends`, not rendered | A chart under Analyse › Laufen | M6 | No |
| G8 | Check-in tag impact, sleep timing variability | Coach only | "Einflüsse" under Analyse › Erholung | M6 | Possible: descriptive only |
| G9 | Free Garmin exercise ("Andere…") | **Done:** #4492 | An input with catalogue suggestions plus "Zuordnen"; the route already accepts any name | M5 | No |
| G10 | Fresh replan preview on request | **Done:** #4500 | "Neu prüfen" / "Plan prüfen" over `adaptive_preview_service.preview()` | M5 | No |
| G11 | Planning brief | Coach only | "Planungsgrundlage" under Kalender › Pläne | M6 | Possible, once G5 and G6 exist |
| G12 | Web search for missing product values | Coach only, needs the model; unreachable since the switch-off (the tool has no MCP scope) | none | — | **Recommended drop.** Produkte keeps manual edit and the database re-check. An MCP client searches the web itself and saves the values with `save_nutrition_product` (`fill_nutrition_product_gaps` has no MCP scope) |
| G13 | Label photo ("Nährwerttabelle fotografieren") | UI, needs the model; unavailable since the switch-off | Option A: keep one key-gated model call for this feature only. Option B: drop it; barcode, manual entry and database lookup stay | M7 | **Recommended B.** Option A keeps a provider client, a key field and error mapping |
| G14 | "Mit Coach besprechen" on a calendar conflict | prefilled prompt | "Verschieben" (done in the switch-off PR) | M3 | — |
| G15 | Other "Mit Coach besprechen", "Kraftstruktur", "Rückkehr planen", "In Coach-Nachricht einfügen", quick actions | prefilled prompts | Removed. Their facts are G2–G11, and editing stays in the unit editor | M1 | — |
| G16 | Context preview | Mehr › Coach & Modell | "Kontext-Vorschau" under Anbindungen › MCP, over `read_coach_context` | M2 | Possible |
| G17 | Undo of a whole Coach turn | chat receipt | Earlier turns: per-change undo in Verlauf. MCP turns: "Änderungen über MCP" | — | — |
| G18 | Analysing an uploaded GPX, FIT or image in the chat | chat only, transient | none | — | **Drop.** Nothing is stored, and the MCP client reads files itself |
| G19 | Automatic morning check-in, automatic session analysis, Coach answer push | Coach | None (athlete decision). Which model-free reminders stay ("Neue Einheit", "Morgenwerte") is decided per event with the athlete in this phase | — | Decided |
| G20 | Navigation, Mehr, model cards | Coach tab, Coach & Modell, OpenAI and Claude cards | Hidden by the switch-off, removed in phase 6 | M1, M2 | — |
| G21 | Approve a staged multi-week plan draft (`coach_plan_artifacts` draft) | MCP only since #4402: `stage_training_plan` and `commit_training_plan` are Schreibend tools, and no screen shows a draft | Kalender › Pläne shows the draft as an "Entwurf" card with its plan checks, "Übernehmen" (commit through the existing plan service, with receipt and undo) and "Verwerfen". Needed, because #4402 lets MCP stage plans; drafts left over from the Coach show there too | M8 | Possible only if MCP clients stop staging drafts; today a staged draft is invisible in the UI |
| G22 | Meal estimation from text or photo (a meal with estimated values and no products) | Coach only: `save_nutrition_entry` with `estimate`/`manual` components; the route accepts them, but no UI sends them | "Schätzung hinzufügen" in "Mahlzeit zusammenstellen": name, kcal, carbohydrates, protein, fat, and "Mengen nur geschätzt" (`estimate_uncertain`) | M8 | No: this is the manual path |
| G23 | Plan generation (a multi-week plan from goals) | Coach (`stage_training_plan`) | The manual path exists: "+ Plan", the unit editor, "Einplanen" in the library, "Zeitraum ersetzen". There is no deterministic generator | — | **Athlete's decision:** manual path only (recommended), or a deterministic template generator as a new feature |
| G24 | Confirm a remote write prepared in the chat (card) | chat only | The named sync buttons cover each remote write except G25; the card itself goes in phase 6 | — | — |
| G25 | Send an illness pause to Intervals.icu with the replan | MCP only: `apply_adaptive_replan` with the illness sync (Schreibend); the UI "Übernehmen" always passes `sync_illness_to_intervals=False` (`adaptive_replan_action.py`) and no route reaches `IllnessPauseSyncService.sync` | An explicit option on the "Plananpassung" card's "Übernehmen" when it pauses for illness ("Auch an Intervals.icu senden"), over the same use case | M9 | Possible, athlete's decision. A drop loses the `SICK` calendar events per pause day on Intervals.icu (`sync/adaptive.py`); the week sync sends units, not these markers. A drop also removes `sync_illness_to_intervals` from `apply_adaptive_replan`, its remote entry in `MCP_FULL_ALLOWED` and "illness pause syncs" from AGENTS.md |

**Generative functions inventory** (#4403 phase 4):
- G12, web search for product values;
- G13, the label photo;
- G18, analysing an uploaded file;
- G22, meal estimation from text or photo;
- G23, plan generation;
- the Coach's analysis and planning texts, whose facts are G2–G11;
- workout and strength structuring from text, whose manual path is the unit
  editor (`unit-editor.js:239-258`).

**Parity check re-keyed to the MCP surface** (done in #4493; the plan-check
label check in #4495; the `session_report` label check comes with G2, and
`OPEN_GAPS` empties as G1, G21 and G25 close). In `tests/test_api_routes_doc.py`, the matrix's tool column becomes "MCP". It
lists every tool in `MCP_SCOPES` (from #4397 and #4402) plus the remaining
specs. The test then requires that:
- the values `MCP only` and `neither` are allowed only for the gaps
  `OPEN_GAPS` names, each with its issue, and `OPEN_GAPS` is empty before
  phase 6;
- every row names an existing UI route;
- a dropped function has neither a row nor a tool;
- every check name that `session_report` can emit and every plan-check
  finding code has a German label in the UI's finding maps
  (`activity-analysis.js`, `plan-views.js`), compared against the backend
  registries.

A new MCP tool therefore fails CI until its UI row exists.

### D4 Phase 7: the data deletion migration, as its own release

As the epic says: a versioned migration in the SQLCipher chain, using the
next schema version at that time (v35 if no other change takes it first).

- It ships as a release of its own.
- It carries the full AGENTS.md evidence and gets a Fable review.
- No export (athlete decision).

**What goes:**

| Data | Where | How |
| --- | --- | --- |
| Messages and their attachments | `messages`; attachments are its JSON column, with no files on disk (`coach_store.stored_attachment_bytes`) | `DROP TABLE messages`; the current DDL no longer creates the table |
| Provider state | kv keys `openai_conversation_id`, `openai_status`, `openai_rate_limits`, `anthropic_status`, `claude_models`, `last_coach_ai_provider`, `chat_generation`, `last_chat_reset_at`, `coach_pending_request`, `selected_model_*`, `selected_thinking_level*`, `selected_service_tier`, `coach_automatic_*`, `morning_checkin_*`; the OpenAI and Anthropic fields of `provider_credentials` | `DELETE` |
| Usage | kv keys `openai_usage`, `anthropic_usage` | `DELETE` |
| Conversation text in in-app receipts | non-`mcp:` rows of `coach_commands`: the receipt's `message` (the stored assistant row with the Coach's full answer, `final_receipt.py`, `turn_failures.py`), the steps' `request.summary`, `constraints` and clarification `question`, the continuation fields (`openai_response_id`, `response_input`, `previous_response_id`, `pending_tool_outputs`), attachment evidence and usage | a JSON rewrite **by allowlist**: only `change_summary` and, per step, `tool`, `changes`, `record_ids`, `snapshot` and the result's `ok` and `status` stay; undo needs nothing else |
| Captured provider requests | `diagnostic_capture_entries` (sanitized OpenAI request bodies, `providers/http.py`) | delete the kv key (one JSON list for all services) |
| Conversation references | `coach_commands.conversation_id` and `coach_plan_artifacts.conversation_id` where the value does not start with `mcp:` (provider conversation ids); MCP-staged drafts keep `mcp:<credential id>`, which their commit checks (`dialogue_plan_scope.py`, `training_plan_artifact_service.py`) | set to `NULL` for non-`mcp:` values only; the columns stay, because dropping them would rebuild both tables for no gain |

**What stays:**
- `coach_commands`, with every receipt's change list. Undo and "Änderungen
  über MCP" need them, and `mcp:` rows are never touched.
- `change_history`.
- `coach_plan_artifacts`, for the drafts of G21.

**Open, for the athlete or the orchestrator:** `coach_action_proposals` holds
chat cards, is bound to sessions, and nothing reads it after phase 6. The
epic lists it neither under "goes" nor under "stays". I recommend dropping it
in the same step.

**Evidence** (the AGENTS.md schema contract):
- A populated upgrade from the frozen v26 baseline through every step. The
  data includes messages, attachments, provider keys, usage, in-app and
  `mcp:` receipts, and drafts. The kept data is checked byte for byte.
- Rollback on a forced failure in the step.
- A same-build restart.
- A restore of an older backup.
- An undo of a pre-migration Coach turn after the migration.
- An MCP-staged draft committed by its credential after the migration.
- No statement in the current code names `messages` (the retention purge in
  `db/bootstrap.py` and the task 1.3 count included).

**Restore of an older backup:** the backup's schema is accepted and upgraded
through the chain, so the deletion runs again on it.

**Backups:**
- The pre-migration copy (#3760) and the newest restore recovery copy (#2914)
  hold the conversations until a newer copy replaces them.
- The nightly copies rotate out after 7 nights.
- Both follow their normal rotation, and the docs say so.

**The remote OpenAI conversation:** the only remote delete is the confirmed
purge (`privacy.py`, D8 of the switch-off). Phase 6 removes the client and
phase 7 deletes the stored id, so a stored OpenAI Conversation would stay at
the provider with no way left to delete it. The athlete decided on 2026-12-05
that the remote copy stays: no delete offer before phase 6. Anthropic keeps
no server-side conversation.

**Release rollback:** an older release refuses the new schema. This is
accepted, because this is the last step and comes after the use period.

**Docs:**
- `docs/schema-history.md`: the new schema row and one sentence on the
  named exception.
- `docs/schema-reference.md` and `docs/kv-catalogue.md`: regenerated.
- `docs/operations.md`: the backup consequence.
- AGENTS.md: the named exception (athlete 2026-11-30, #4404), word-neutral.

### D5 Docs, instructions and tests (phase 6)

**AGENTS.md.** The `instruction_words` count must not grow. The text is
drafted on the then-current version after #4397 and #4402:
- Project scope: "…, and OpenAI Responses or the Claude API (Anthropic
  Messages), explicitly selected." → "…; coaching runs in the athlete's MCP
  client".
- "Chat uses saved profile/…" → "The MCP context uses saved profile/…".
- "OpenAI Conversation state is dialogue continuity only." is cut.
- "or a Coach turn of the athlete's stored message" → "or an MCP call
  within its credential's scope; scheduled client runs use a Lesend
  credential only". The Schreibend list ("Schreibend, capped across clients:
  … no other delete/archive …, conflict resolution, full resync, other
  syncs") is carried forward unchanged, without "replace the stored message".
- "Preserve explicit model selection … no cross-provider fallback. There is no
  in-app voice input…" → "The app calls no model provider (#4404)."
- "sanitized Coach request/response bodies" → "sanitized MCP request logs".
- The live eval's `--key-file` and "the one live model run" go.

**README.** 1,605 words today; the count must not grow:
- the title and lead drop the model selection;
- feature 1 becomes "Coaching over MCP with receipts and undo";
- the `OPENAI_*`, `ANTHROPIC_*` and `IN_APP_COACH` rows go, as do the two
  provider rows;
- the setup line drops "add the OpenAI key";
- `DATA_RETENTION_DAYS` prunes snapshots and receipts.

**docs/:**
- `coach.md` becomes the MCP context and tool reference.
- Updated: `configuration.md`, `setup.md`, `operations.md`, `features.md`,
  `view-catalogue.md`, `provider-endpoints.md`, and `ui-coach-parity.md`
  (D3).
- Generated: `api-routes.md`, `kv-catalogue.md`, `bootstrap-contract.md`.
- Deleted: `coach-dialogue-evaluation.md`; the two
  `openai-decisions-coach-routing-*` documents went already (#4625).
- `openspec/config.yaml` drops "and OpenAI Responses".

**Tests:**
- The tests of removed modules go with them, and the live eval goes with its
  guard rule.
- The context tests that guard what MCP serves switch their entry point to
  `read_coach_context`.
- The removal map lists both groups.
- No guard is relaxed beyond the removed feature it guarded, and the PR names
  each removed guard with its feature.

## Removal map (phase 6)

Line counts are `wc -l` at the inspected revision. GO totals: `backend/coach`
about 7 100, `backend/providers` about 4 100, `backend/http_api` about 750,
`public/coach.js` 2 505, whole test files about 22 200; plus trims (about 230
CSS rule lines, parts of `index.html`, `views.js`, `state.js`, `auth.js`,
`server.py` and about 20 mixed test files).

### Shared dependencies of the MCP code on removed code

Each must be cut before its target goes (the providers PR of phase 6 does the moves first; move 5 only as far as D2 says):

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
   conversation transport. Remove both; MCP writes run under `MCP_FULL_AUTHORITY`,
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
   `coach_store.draft_artifact_refs`, rewritten to select drafts by status
   alone (D1 table).

Also reaching removed state, kept with a change:
- `adaptive_apply._require_next_message`, `dialogue_plan_scope.py`, `dialogue_action.py`
  read the `messages` table to tie an approval or plan scope to the athlete's
  own message; they become scope checks (D2).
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
| all other files (`activity_read_tools`, `athlete_record_tools`, `authorization`, `capabilities`, `change_receipts`, `library_plan_tools`, `mcp_credentials`, `mcp_writes`, `outcomes`, `plan_artifact_tools`, `planning_*_tools`, `profile_update`, `proposal_models`, `proposal_validation`, `read_tools`, `service`, `session_checks`, `sync_tools`, `tool_dispatch`, `tool_preparation`, `tool_registry`, `tool_replay`, `tool_schemas`, `tool_specs`, `training_patch`, `training_template_tools`, `turn_undo`, `mcp_packs`, `mcp_snapshots`) | STAY | MCP core |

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
| `backend/nutrition/catalog.py`, `nutrition/meal_library.py` | TRIM their imports of `photo` and `web_search` per G12 and G13 |
| `backend/db/bootstrap.py` | TRIM the retention purge of `messages` (phase 7 at the latest) |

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

The mockups are rendered from the demo fixture (`scripts/demo-container.ps1`,
`scripts/mockup_capture.mjs`), using the app's own CSS, components and
helpers on synthetic values. They are kept with the PR for the athlete and
are not tracked:

- **M1:** four tabs.
- **M2:** Mehr and Anbindungen without the Coach.
- **M3:** "Verschieben" on a calendar conflict.
- **M4:** archived planned units.
- **M5:** the Kalender gaps G2–G5, G9 and G10.
- **M6:** the Analyse gaps G6–G8 and G11.
- **M7:** Produkte without the label photo.
- **M8:** approving a plan draft (G21) and entering a meal estimate (G22).
- **M9:** the illness-pause sync option on "Übernehmen" (G25).

## Risks / Trade-offs

- **The in-app verdict is gone.** This was decided. The facts behind it become
  visible in the UI (G2–G11), and MCP gives the verdict.
- **A large deletion PR can hide a regression.** Phase 6 ships in three
  slices, each green on its own, and every slice runs the MCP tests and the
  import-graph test.
- **The gate simplification is a guard change.**
  - Each removed guard protects only a removed in-app turn.
  - Each scope check is the `MCP_FULL_AUTHORITY` check of today, and each
    wording guard MCP reaches becomes a denial.
  - The change gets a Fable security review.
- **Old links to `#coach` keep working.** They redirect, as set up by the
  switch-off.
- **Model variables left in `.env` are ignored.** One content-free startup
  notice names them.
- **Phase 7 is one-way.** It is its own release after the use period, with a
  verified pre-migration copy (#3760).

## Migration Plan

1. **Phase 1:** done. #4413 shipped the switch-off in 2.2.48 (`IN_APP_COACH`,
   CC16, MU18). The purge keeps a real OpenAI client built outside the
   off-transport (`PROVIDER_MODEL_TRANSPORT`), and its remote delete is the one
   provider call the recorder test allows.
2. **Phase 4, UI parity.** One PR per gap, with nothing removed. It needs the
   athlete's decisions and the mockups.
   - Done (2026-12-02): G4, G5, G9, G10 and the re-keyed parity check.
   - Kalender: G1 and G21 as decided.
   - Session and analysis: G2, G3, G6, G7, and G8 and G11 as decided.
   - Ernährung: G22, and G12 and G13 as decided.
   - The import-graph test with its allowlist.
3. **Phase 6, code removal, release 2.3.0** (athlete, 2026-12-01). The PRs are
   prepared with auto-merge **off**. The orchestrator merges them as one batch,
   outside the daily release window (10:30–12:30 UTC), and dispatches 2.3.0
   right after, so no 2.2.x patch ships a partial removal. Stacked PRs follow
   the stacked auto-merge rule: auto-merge only after the retarget to
   `develop`, and here not at all, because the batch is merged by hand. Each PR
   carries the spec deltas of the capabilities it changes. Three PRs:
   - Chat UI, automations and push: about −4,000 production and −6,000 test
     lines.
   - Providers, settings and the turn machinery, including the moves of
     D1 (move 5 only its wiring, D2): about −8,000 production and −14,000 test lines.
   - The write gate's single authority model with its Fable review, plus the
     AGENTS.md and README rewrite.
4. **Phase 7, the data deletion migration.** A later release of its own,
   after 2.3.0, about +200/+500 lines, with full evidence.

Until phase 7, each PR can be undone with a plain revert.

## Open Questions

Answered by the athlete on 2026-12-05, with the mockups (recorded on #4404):
- **Build as mocked:** G2 (#4606), G3 (#4607), G6 (#4608), G7 (#4609),
  G22 (#4610), G21 option A, the draft card (#4645), and G25 option A, the
  "Auch an Intervals.icu senden" switch (#4646).
- **G1:** option B. Dated units are only deleted, with undo; archiving them
  goes, also over MCP (#4647).
- **Dropped in phase 6:** G8, G11, G16, G12 (web search) and G13 (label photo).
- **G23:** the manual plan path only.
- **G19:** "Neue Einheit" and "Morgenwerte" stay; the Coach answer push goes.
- **Remote OpenAI conversation:** it stays at the provider (D4).
- **Also decided:** the app is named "Pacecraft" (#4648), and the profile
  section "Quellen & Coach" is dissolved, with "Coaching-Stil" moving to
  "Person" (#4649).

Still open, for the orchestrator:
- **Phase 7:** also drop `coach_action_proposals`?
