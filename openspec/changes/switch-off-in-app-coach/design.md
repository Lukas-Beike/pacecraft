## Context

Epic #4403, phase 1: right after MCP slice 2 (#4397) merges, the in-app
Coach is switched off: no provider calls, worker and automations off, Coach
tab hidden, API-key and provider settings inert, all reversible by
configuration. Removing code is phase 6 and deleting conversations is phase 7
(change `remove-in-app-coach`).

Inspected revision: `develop` at 47c9f831afc plus #4397
(`feat/mcp-slice-2-write`). Every touch point below was found in source; the
list is re-checked on the merged revision (task 1.1).

## Goals / Non-Goals

**Goals:**
- One switch that guarantees zero model-provider traffic.
- An app without any Coach surface, opening on the Kalender.
- Unchanged stored data, so `on` restores the previous state exactly.
- MCP unaffected.

**Non-Goals:**
- Removing code, settings or data (phases 6 and 7).
- New UI paths for Coach-only functions (phase 4). The one exception is the
  calendar conflict hint (D6), which would otherwise show a button that does
  nothing.

## Decisions

### D1 One environment switch, off by default

`IN_APP_COACH` is read by `backend/config.py` with the existing `_env_bool`
helper (default `False`). It becomes the field `AppConfig.in_app_coach`.

- **Why an environment variable, not a UI setting.** The athlete asked for
  "reversible by configuration". An environment switch cannot be flipped by
  an MCP client or a script holding a session. It also survives a restore,
  which would otherwise bring the old setting back.
- **The default is off,** so the release itself switches the Coach off. The
  athlete restores it with `IN_APP_COACH=on` and a restart; nothing else is
  needed.
- **Diagnostics** show the value under configuration.

Alternative rejected: a kv setting. A restore of an older backup would bring
it back, and it would need a UI and a CSRF route of its own.

### D2 One choke point for provider traffic

`server.py` builds the model transport (`build_model_transport`) and the
OpenAI client. With the Coach off, it builds `CoachOffTransport` instead, a
small class in `backend/providers/model_wiring.py` behind the same seam.
`complete`, `stream` and `request` raise `AppError(409, "Der In-App-Coach ist
ausgeschaltet.", reason="coach_off")` before any socket opens.

This one substitution covers every model caller:

| Caller | Today | Off |
| --- | --- | --- |
| Chat turns, conversation provisioning and recovery (`conversation.py`, `conversation_recovery.py`, `structured_turn.py`) | provider requests | never reached (routes 409, worker not started); the transport would refuse anyway |
| In-app impact classifier (`turn_write_gate.build_impact_classifier`) | provider request | never reached; MCP turns already have no classifier (#4397) |
| Label photo (`nutrition/photo.py`, `POST /api/nutrition/products/extract`) | provider request | 409 `coach_off`; the button is hidden (D5) |
| Web search for product values (`nutrition/web_search.py`) | provider request, Coach tool only | `unavailable` result (existing path) |
| Connection checks `openai`, `anthropic` (`connection_check_probes.py`) | HTTP probe | the probe returns "aus" without a request; the cards are hidden |
| Remote OpenAI conversation delete in the confirmed local purge (`privacy.py:397-414`) | HTTP delete | see D8 |

A test (task 3.1) replaces the HTTP opener with a recorder, drives each path
with the Coach off, and asserts that no request names an OpenAI or Anthropic
host. The transport test asserts the refusal happens before any network call.

### D3 Worker, jobs and automations

- `server.py:1101` starts `COACH_JOB_WORKER` only when the Coach is on. The
  resume of interrupted turns is skipped too.
- `backend/sync/scheduler_wiring.py:151-154` queues automatic turns only when
  the Coach is on. The scheduler receives `coach_background_jobs=None`, a
  value the code already handles.
- **Queued or running in-app turns at the first start with the Coach off**
  end through the existing interrupted-turn outcome (`turn_failures`,
  "abgebrochen"). Their receipts and tracked changes stay, and undo still
  works.
  - Why end them: a turn that resumed weeks later after `on` would act on
    stale context.
- **The stored `coach_automatic_turns` setting is kept,** so `on` restores
  it. Its effective value is off while the Coach is off.
  - `backend/push/checks.py:136-143` reads the stored setting today. It reads
    the effective value instead, so "Morgenwerte" and "Neue Einheit" go out
    at once and are not held back for a turn that never runs.
- The sync foreground-busy check (`sync/wiring.py:149`) and the restore's
  Coach-job wait (`backup/restore.py`) see an idle job store. No change is
  needed.

### D4 HTTP routes

One guard, `coach_routes_enabled(config)`, sits in `backend/http_api/wiring.py`
around the route groups. With the Coach off, these routes answer 409
`coach_off`, after authentication and CSRF exactly as today (no route loses a
check):

- `/api/chat/*`: history, stream, post, cancel.
- `/api/coach/*`: actions confirm, cancel and execute; Coach reads.
- `PUT /api/settings/model`, `/thinking-level`, `/service-tier` and
  `/automatic-turns`.
- `/api/context-preview`.
- `PUT /api/settings/credentials` when the body names an OpenAI or Anthropic
  field. The other providers' fields keep working. Stored model keys are
  neither shown as usable nor changed.

These routes stay unchanged, because they serve past Coach turns and MCP:

- `/api/change-history*`, including `undo-turn`;
- `/mcp` and the MCP card routes;
- every planning, nutrition, body and sync route.

`GET /api/bootstrap` keeps its shape and adds `coach: {"in_app": false}`.
With the Coach off it leaves out these fields (`null`, as when unset):
`messages`, `messages_next_cursor`, `coach_quick_actions`, `morning_checkin`,
`model`, `service_tier`, `thinking_level`, `usage`, `usage_month` and the
provider summaries. It still sends `configured.coach=false`. The bootstrap
contract doc and its test follow.

### D5 Frontend

`AppState.state.data.coach.in_app === false` drives every change:

| Surface | Off |
| --- | --- |
| Bottom navigation | four tabs (Kalender, Analyse, Ernährung, Mehr); Alt+1…4 shift, as the shortcut list shows (mockup M1) |
| Default route | `plan/overview`; `#coach` and `#more/coach` redirect to `#plan/overview` and `#more/connections` (old push links, bookmarks) |
| Mehr | no "Coach & Modell" segment; Anbindungen without the OpenAI and Claude cards (M2) |
| Mehr › App | no automatic-turn chips; the "Coach" notification type is hidden |
| Kalender | no "Mit Coach besprechen" on planned or performed units, pause days, strength structure or "Andere…" Garmin exercise; the adaptive notice loses "Coach fragen" (the card's "Übernehmen" stays); the conflict hint per D6 |
| Ernährung › Produkte | "Nährwerttabelle fotografieren" hidden (M7); "In Coach-Nachricht einfügen" hidden |
| Copy | texts that name the Coach as the actor (empty library, model tooltips) are hidden or reworded |

`coach.js` stays loaded but does not set up its events. `changesLine` and
`undoCoachTurn` keep serving "Änderungen über MCP" (#4397). The service
worker's precache list is unchanged, so the switch needs no new
service-worker version.

### D6 Calendar conflict hint

The hint "Ein Termin an diesem Tag erlaubt kein Training" has one button,
"Mit Coach besprechen". With the Coach off, that button becomes "Verschieben"
and opens the card's existing day strip (#2194) (mockup M3). This is the only
new UI behaviour in this PR, because a hidden button would leave the warning
with no action.

### D7 What stays stored and untouched

- `messages` and their attachments;
- the Coach kv keys (conversation id, pending request, model, thinking level,
  tier, automatic turns, usage, provider status);
- the stored OpenAI and Anthropic keys;
- `coach_commands`, `coach_plan_artifacts` and `coach_action_proposals`
  (open cards expire through their existing `expires_at`);
- `change_history`.

No schema change and no migration.

Staged Coach plan drafts (`coach_plan_artifacts` with status `draft`) cannot
be reached while the Coach is off. Phase 4 gives them a UI path (G21).

### D8 Confirmed local purge and the remote OpenAI conversation

Today the athlete-confirmed local purge also deletes the remote OpenAI
conversation (`privacy.py:397-414`). That is a provider call.

**Recommendation:** keep it as the single allowed provider call while the
Coach is off. It is an explicit, typed-confirmation erasure of the athlete's
own data at OpenAI, not coaching, and skipping it would leave data remote that
the athlete asked to delete. The purge result names it as today.

This is for the orchestrator to confirm. The alternative is to skip it and
report "nicht entfernt: In-App-Coach ausgeschaltet".

### D9 MCP is unaffected

- The MCP surface reads the Coach's texts, tools and context, and none of them
  call a model.
- MCP writes run under `MCP_AUTHORITY` without a classifier (#4397).
- The test `tests/test_mcp.py` and the #4397 write tests run with the Coach
  off.

## Risks / Trade-offs

- **The label photo is unavailable while the Coach is off.** It needs a model.
  This is reported to the athlete with the phase 4 inventory (G13). Barcode,
  manual entry and database lookup stay.
- **The Coach's past answers are not visible while off.** They are only chat
  messages, and no other screen shows them. `on` shows them again; phase 7
  deletes them (athlete: no export).
- **Tests that exercise the Coach need it on.** The test support sets
  `IN_APP_COACH=on` for the existing Coach suites, and a new focused suite
  covers off. The browser fixture runs off by default; the chat browser specs
  set it on.
  - Mitigation for the risk that a suite silently runs with the wrong value:
    one test asserts that the default is off and that each Coach suite sets
    it explicitly.
- **A forgotten provider caller.** Covered by the D2 choke point and its
  recorder test.

## Migration Plan

1. A regular release, with no schema change and no pre-migration backup.
2. The first start with the Coach off ends any queued in-app turn (D3) and
   logs one content-free line with the count.
3. Rollback is `IN_APP_COACH=on` and a restart, or the previous release.
4. Docs:
   - `docs/configuration.md` gets the `IN_APP_COACH` row;
   - the README environment table gets one row, offset by shortening the
     `OPENAI_API_KEY` row ("only with `IN_APP_COACH=on`") so the word count
     does not grow;
   - `docs/features.md` notes that coaching runs over MCP;
   - `docs/bootstrap-contract.md` and `docs/view-catalogue.md` are
     regenerated or updated.
5. AGENTS.md is unchanged. Its model-selection rule still holds for `on`; the
   rewrite is phase 6.

## Open Questions

- D8: the remote OpenAI conversation delete in the confirmed purge while the
  Coach is off. Recommended: keep it.
