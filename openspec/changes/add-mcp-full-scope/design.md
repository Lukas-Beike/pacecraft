## Context

Slice 2 (#4397) runs MCP writes under `MCP_AUTHORITY`. That authority is
`mcp_origin`, never `athlete_started`, has no classifier, and denies every
delete, bulk, whole-plan, approval and remote write. The Coach decides those by
the athlete's own stored words: through the impact classifier, the sync wording
or the next-message approval. An MCP call has neither. The athlete decided that
one explicit scope may run them anyway (#4402). Deletes and archives stay out.
Epic #4403 makes MCP the only coaching path: the in-app Coach is switched off
(#4404), the scope is standing, and the illness override stays in the app.
This revision folds in the Fable design review of #4406 (GO with required
changes) and the orchestrator's decisions on its optional items.

## Goals / Non-Goals

**Goals**

- A full scope that runs planning bulk changes, whole plans, approvals, bounded
  syncs and a normal refresh. It must be narrow and capped, bound to one client
  address and visible at once. Each bulk change must be undoable from a
  snapshot.
- The exclusions are enforced inside `check_write` by an explicit allowlist,
  never by the offered tool list alone. A tool added later is denied until it
  is allowed by name.
- Every other Coach check stays in force:
  - request validation and the scope, object and period checks;
  - the plan guard, transactions, receipts and the change history.
- The design does not depend on the in-app turn.

**Non-Goals**

- No delete or archive over MCP, except two narrow cases:
  - the bounded Garmin removal of the app's own future workouts (decision 7);
  - the one superseded plan inside a replace (decision 5).
- No illness override, and no clearing or shortening of a reported illness,
  over MCP.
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
   - Revoking a full credential cancels its queued MCP-started jobs.
   - The chip uses the warning color, and the scope label never wraps.
2. **Client address binding.**
   - The create names `client_address`: one address inside
     `MCP_ALLOWED_NETWORKS`, kept as a /32 or /128.
   - The create refuses, with 400, an address that is a default gateway, a
     `TRUSTED_PROXY_IPS` entry, loopback, or one of the server's own interface
     addresses.
   - Admission compares the socket peer, never a forwarded header. The binding
     is checked:
     - before the failed-auth refund;
     - before the `last_used_at` touch;
     - again under the write lock (decision 4).
   - A valid full token from another peer is refused with the same 401 answer
     and the same failed-auth bucket as a bad token. It is counted in the
     diagnostics and notified (decision 10).
   - Residual: the binding narrows who can use the token; it does not
     authenticate the client. The caps are the real control.
3. **Authority with an explicit allowlist.** `MCP_FULL_AUTHORITY` is
   `TurnAuthority(mcp_origin=True, mcp_full=True)`. It is still never
   `athlete_started`.
   - `check_write` consults `MCP_FULL_ALLOWED`, a constant naming per tool what
     the full scope may do:
     - `bulk`: confirmed only for `stage_training_plan`,
       `commit_training_plan`, `replace_training_plan`,
       `apply_training_changes`, `apply_training_patch`,
       `apply_workout_library_plan` and `update_training_plan`;
     - `approval`: only `apply_adaptive_replan`;
     - `remote`: only `start_intervals_plan_sync`, `sync_competitions` and
       `push_strength_to_garmin`;
     - `refresh`: only `start_provider_refresh`, never `full_resync`.
   - DELETE is never confirmed, except the bounded archive of decision 5.
   - `remote_write` is forced to `False` for every tool outside the three
     remote tools, before the Coach's preparation runs.
   - The deny matrix is generated from `TOOL_SPECS`. A test asserts that every
     spec is either allowed by name with its kinds or denied, so a new tool is
     denied by default.
   - `resolve_training_sync_conflict`, `undo_training_change`,
     `check_provider_connection`, the Wahoo workout writes and every delete
     tool stay denied.
4. **Every full-scope call goes through the write lock.**
   - All full-scope tools, the refresh included, run under the process-wide
     MCP write lock and leave a receipted step on the MCP turn. The early
     return for tools outside `TOOL_DOMAIN` does not apply to them.
   - Under the lock, the server re-checks the credential's current scope
     (`full`) and its bound peer. `may_write` becomes `scope_of(id)`, compared
     per tool.
5. **Archive inside replace.** `replace_training_plan` may archive exactly the
   one named, active superseded plan, only when:
   - its revision is unchanged since the call read it;
   - it is inside the call's snapshot.

   Every removing action or status alias in `apply_training_changes` and
   `update_training_plan` (delete, remove, archive, cancel-to-delete, the
   archived statuses) stays denied, with one test per alias.
6. **Approval binding.** In the app, the approval must be the first athlete
   message after the preview. Over full scope, `apply_adaptive_replan` must
   instead:
   - name the `preview_id` of the latest stored preview (else 409, as now);
   - find that preview at most 30 minutes old;
   - find it not yet applied;
   - pass `approved: true`.

   A preview is applied once. An MCP apply may not end an approved illness
   pause (decision 8). Its illness sync to Intervals.icu counts as a remote
   sync.
7. **Bounded syncs.**
   - `start_intervals_plan_sync` over MCP:
     - accepts `sync_scope` only `created` or `selected`;
     - covers only units dated today to today+28 days;
     - denies `all_pending` and `repair`;
     - refuses a sync whose plan carries more than 14 remote deletions, with
       guidance naming the app.
   - `sync_competitions` follows the same window and deletion limit.
   - The Garmin removal over `push_strength_to_garmin` covers only the app's
     own linked future workouts in the same window, at most 7 per call.
   - The created, changed and deleted counts go into the receipt and the push.
8. **Illness over MCP.** `illness_confirmation` stays `False` for every MCP
   scope, so a blocking `illness_hard` finding is refused with guidance naming
   the app.
   - Over MCP, `save_checkin` (both scopes) may set or extend a reported
     illness, but never clear or shorten one: it refuses with app guidance a
     check-in that ends an illness the plan guard currently reads as reported.
   - An MCP `apply_adaptive_replan` may not end an approved illness pause.
   - Both get tests.
9. **Caps, persisted and reserved.**
   - Caps live in `mcp_write_state` over a rolling 24 hours (call timestamps,
     not the local day), across credentials:
     - 3 bulk operations, meaning any call whose impact contains BULK,
       whole-plan calls included;
     - 3 approvals;
     - 4 remote syncs;
     - 4 refreshes.
   - A cap is reserved and committed in the lock before the call runs or its
     job is enqueued, and a remote call is never refunded, even when it fails.
   - A job retry the sync worker makes is not a new MCP write.
   - The records of a confirmed bulk call count against the tool's own limits
     (`COACH_TRAINING_CHANGE_LIMIT`), not against the per-domain record budgets
     of #4401. The 25 writes per turn stay.
   - A call over a cap is denied before it runs, with `cap_exceeded` and the
     MCP cap guidance.
10. **Visibility.**
    - Every full-scope call is a step of the MCP turn, with its receipt.
      "Änderungen über MCP" marks a turn holding one with "Vollzugriff".
    - While a full credential exists, the informational push of type
      `mcp_action` is always on. It is sent for:
      - remote syncs and approvals;
      - bulk and whole-plan calls;
      - cap hits;
      - a valid full token from the wrong peer.

      The card warns when no push subscription exists.
    - The diagnostics' `mcp` section counts cap hits and wrong-peer attempts,
      counts only.
    - Undo is the whole-turn undo: local changes are restored, and a remote
      sync is not reversed remotely, exactly as in the app.
11. **Undo snapshot.**
    - Before a bulk call runs, the server stores in the call's transaction a
      snapshot of every plan unit and plan it may touch: ids, revisions and
      contents.
    - The snapshot lives under its own KV key per turn,
      `mcp_snapshot:<turn id>`. The receipt holds only that reference and the
      snapshot's sha256.
    - Limits: 2 MiB per call and 4 MiB per turn. Over a limit or on a store
      failure, the call is refused before any write (`snapshot_too_large`,
      `snapshot_failed`).
    - Retention is 30 days, always keeping the newest 3. It is pruned in the
      storing transaction and deleted by the local data purge.
    - The undo of a bulk call restores from the snapshot, authoritatively and
      all-or-nothing. It refuses when a unit's revision changed since the
      snapshot.
12. **AGENTS.md.** The #4389 exception is rewritten to cover #4402,
    word-neutral, and also names the two "Important boundaries" bullets it
    touches: implicit remote workout writes, and adaptive replanning only after
    preview approval. For example: "a read_write MCP credential replaces the
    stored message for budgeted local writes and the #3403/#3559 body push; a
    full one (#4402) also, capped and bound to one client, for planning bulk,
    whole plans, a named preview approval and bounded Intervals.icu/Garmin
    syncs, which also covers the remote-write and replan bullets above; never
    deletes, archives or the illness override; read credentials never write."
    - It names the Remote Control path as the supported way to coach from the
      phone.
    - The rest of the file is trimmed to keep the word count.
13. **Docs.** `docs/setup.md` states the conditions for a full credential:
    - the client's image is pinned by digest, with no automatic update;
    - the client has a fixed IP;
    - no Docker socket and no host mounts;
    - an egress allowlist for the app and Anthropic;
    - two-factor login on the Claude account.

    For Unraid macvlan containers, it says to give the container a fixed IPv4
    and to enable "Host access to custom networks" when the app runs on the
    same host. It also warns that provider and food-database text can steer a
    client, so a full credential widens what such text can cause.

## Risks / Trade-offs

- **Prompt injection.** Provider, calendar or food text could steer a client
  with a full credential into a sync or a plan replace. Mitigations:
  - the allowlist;
  - bounded syncs (window, scopes, deletion limits);
  - the rolling caps;
  - the always-on push;
  - receipts, the undo snapshot and whole-turn undo;
  - no deletes and no illness override or clear;
  - the docs conditions.

  Residual: remote syncs are not reversed by undo.
- **Token theft.** A stolen full token acts only from its bound client address.
  Mitigations:
  - LAN-only admission;
  - the /32 binding;
  - one full credential;
  - 30-day idle expiry;
  - caps;
  - the push on misuse and wrong peers;
  - one-tap revoke, which cancels queued jobs.

  Residual: a process on the bound machine itself, and address spoofing on the
  LAN. The binding narrows; it does not authenticate.
- **Trust in the client.** Approvals rest on the client's claim that the athlete
  asked. This is the accepted trade-off of #4402: standing, with no arming
  window, per epic #4403.

## Migration Plan

There is no schema change. Existing `read` and `read_write` credentials are
unchanged. A full credential exists only after the athlete creates one.
Rollback: revoke it. An older build treats a record with an unknown scope as
invalid and removes it, so a downgrade revokes the full credential. It ignores
`mcp_snapshot:*` keys, which the purge deletes.

## Open Questions

None. The review's optional items were decided by the orchestrator on
2026-11-30 (decisions 1, 9 and 10).
