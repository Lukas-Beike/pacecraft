## Context

Slice 2 (#4397) runs MCP writes under `MCP_AUTHORITY`. That authority is
`mcp_origin`, never `athlete_started`, has no classifier, and denies every
delete, bulk, whole-plan, approval and remote write. The Coach decides those by
the athlete's own stored words: through the impact classifier, the sync wording
or the next-message approval. An MCP call has neither. The athlete decided that
one explicit scope may run them anyway (#4402). Deletes and archives stay out.
Epic #4403 makes MCP the only coaching path: the in-app Coach is switched off
(#4404), the scope is standing, and the illness override stays in the app.

## Goals / Non-Goals

**Goals**

- A full scope that runs planning bulk changes, whole plans, approvals, the
  named syncs and a normal refresh. It must be narrow, capped, bound to one
  client and visible at once. Each bulk change must be undoable from a
  snapshot.
- Every other Coach check stays in force:
  - request validation and the scope, object and period checks;
  - the plan guard, transactions, receipts and the change history.
- The design does not depend on the in-app turn, which #4404 switches off.

**Non-Goals**

- No delete or archive over MCP: not local and not remote, except the Garmin
  removal of the app's own workouts, which the decision names.
- No illness override over MCP.
- No change to "Lesen" or "Schreiben".
- No classifier over MCP: the server never sees the athlete's text.

## Decisions

1. **Scope and credential.**
   - The new scope `full` is labelled "Vollzugriff" in the card.
   - Creating one needs `APP_PASSWORD` (as every credential does) plus
     `confirm_full: true`, which the UI sends only after a checkbox naming what
     the scope can do.
   - At most one full credential exists. A second create answers 409 and names
     the existing one.
   - Its idle expiry is 30 days, not 90.
   - No route changes a scope. Upgrading means a new credential, and revoking
     stays one tap.
   - The chip uses the warning color, and the scope label never wraps.
2. **Client address binding.**
   - The create names `client_address`: one address inside
     `MCP_ALLOWED_NETWORKS`, kept as a /32 or /128.
   - Admission compares the socket peer, never a forwarded header, as for all
     MCP admission. A full token from any other peer is refused with the same
     401 answer and the same failed-auth bucket as a bad token, so it is
     useless elsewhere on the LAN.
   - Changing the address means a new credential.
3. **Authority.** `MCP_FULL_AUTHORITY` is `TurnAuthority(mcp_origin=True,
   mcp_full=True, remote_requested=True, provider_requests={garmin},
   garmin_removal_requested=True)`. It is still never `athlete_started`.
   - `_classifier_denial` uses a fixed verdict instead of the classifier:
     - BULK is confirmed only in the planning domain;
     - DELETE is never confirmed;
     - an approval is confirmed only when the call names the latest preview
       (decision 5).
   - A guard added later that decides by `athlete_started` therefore stays
     closed for MCP.
   - `check_provider_connection` and the full resync stay denied.
   - Wahoo workout writes stay denied: `provider_requests` holds only Garmin.
4. **Replace archives the old plan.** `replace_training_plan` archives the
   superseded plan as part of the replace: tracked, undoable, in the snapshot,
   and counted as the whole-plan operation. A call that only archives or
   deletes stays denied, including `update_training_plan` with status archived
   and unit removal actions. *Review point.*
5. **Approval binding.** In the app, the approval must be the first athlete
   message after the preview. Over full scope, `apply_adaptive_replan` must
   instead:
   - name the `preview_id` of the latest stored preview (else 409, as now);
   - find that preview at most 30 minutes old;
   - find it not yet applied;
   - pass `approved: true`.

   A preview is applied once. Its illness sync to Intervals.icu counts as a
   sync.
6. **Illness override stays in the app** (epic #4403).
   `illness_confirmation` stays `False` for every MCP scope. A plan write that
   produces a blocking `illness_hard` finding is refused, with guidance naming
   the app.
7. **Envelope.** For the full-scope remote tools, the server lets the client
   set `_request.target`, `remote_write` and `sync_scope`. The Coach's request
   preparation then validates them as in the app (`remote_scope_denied`,
   `request_target`). `source_message_ids` stays server-set. This validation
   belongs to the shared tool layer and does not depend on an in-app turn.
8. **Caps.** These are persisted in `mcp_write_state.daily`, next to writes and
   records, per local day and across credentials:
   - 3 bulk or whole-plan operations;
   - 3 approvals;
   - 6 syncs and refreshes.

   The records of a confirmed bulk or whole-plan call count against the tool's
   own limits (`COACH_TRAINING_CHANGE_LIMIT`), not against the per-domain
   daily record budgets of #4401. The 25 writes per turn stay. A call over a
   cap is denied before it runs, with `cap_exceeded` and the MCP cap guidance.
   The refresh counts as a sync.
9. **Undo snapshot.**
   - Before a bulk or whole-plan call runs, the server stores, in the call's
     transaction, a snapshot of every plan unit and plan the call may touch
     (ids, revisions, contents) on the MCP turn's `coach_commands` row.
   - The whole-turn undo restores from the Coach's tracked changes and, where
     those are incomplete, from the snapshot.
   - A call whose snapshot cannot be stored is refused.

   *Review point:* the snapshot's size limit, and its retention with the turn.
10. **Visibility.**
    - Every full-scope call is a step of the MCP turn, with its receipt.
      "Änderungen über MCP" marks a turn holding one with "Vollzugriff".
    - A remote sync or an approval sends an informational Web Push of the new
      type `mcp_action`, for example "Über MCP: Plan zu Intervals.icu
      synchronisiert". It is on by default and can be switched off in the push
      settings like the other types. *Review point: always on?*
    - Undo is the whole-turn undo: local changes are restored, and a remote
      sync is not reversed remotely, exactly as in the app.
11. **AGENTS.md.** The existing #4389 exception is rewritten to cover #4402,
    word-neutral, for example: "a read_write MCP credential replaces the stored
    message for budgeted local writes and the #3403/#3559 body push; a full one
    (#4402) also for capped planning bulk, whole plans, named approvals and
    Intervals.icu/Garmin syncs; never deletes, archives or the illness
    override; read credentials never write."
    - It names the Remote Control path as the supported way to coach from the
      phone: a Claude Code session on the athlete's machine, opened from the
      Claude app.
    - The rest of the file is trimmed to keep the word count.
12. **Docs.** `docs/setup.md` will say:
    - recommend "Vollzugriff" only for your own computer or a container whose
      image is pinned by digest;
    - use "Lesen" for third-party images such as claude-in-container;
    - restrict the container's egress to the app and Anthropic where feasible;
    - turn on two-factor login for the Claude account that opens Remote
      Control;
    - text from providers and food databases can steer a client, so a full
      credential widens what such text can cause.

## Risks / Trade-offs

- **Prompt injection.** Provider, calendar or food text could steer a client
  with a full credential into a sync or a plan replace. Mitigations:
  - provider text is marked as data;
  - the daily caps;
  - the immediate push;
  - the receipts, the undo snapshot and the whole-turn undo;
  - no deletes and no illness override;
  - the docs recommendation.

  Residual: remote syncs are not reversed by undo.
- **Token theft.** A stolen full token acts only from its bound client address.
  Mitigations:
  - LAN-only admission;
  - the /32 binding;
  - one full credential;
  - 30-day idle expiry;
  - caps;
  - the push on every remote action;
  - one-tap revoke.

  Residual: a process on the bound machine itself. The container and the
  separate OS user are the boundary there.
- **Garmin removal.** Over MCP this is a remote delete of the app's own
  workouts. The decision allows it; it counts as a sync.
- **Archive inside replace.** See decision 4.
- **Trust in the client.** Approvals rest on the client's claim that the athlete
  asked. This is the accepted trade-off of #4402: standing, with no arming
  window, per epic #4403.

## Migration Plan

There is no schema change. Existing `read` and `read_write` credentials are
unchanged. A full credential exists only after the athlete creates one.
Rollback: revoke it. An older build treats a record with an unknown scope as
invalid and removes it, so a downgrade revokes the full credential.

## Open Questions

- Should the push type be always on (decision 10)?
- Is archive-inside-replace acceptable (decision 4)?
- What size limit and retention should the snapshot have (decision 9)?
