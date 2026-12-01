## Context

The full scope (#4402: E1 #4415, E2 #4419, E3 #4422, plus #4428 and #4430)
runs planning bulk changes, whole plans, a named approval, bounded syncs and a
refresh. All of it is bound to one client, runs under the write lock, and
re-reads its authority from the store. It still excludes:
- deletes and archives (except the superseded plan inside a replace);
- every illness decision;
- competition syncs beyond 28 days;
- syncs outside today to +28 days.

The athlete reversed these exclusions on 2026-12-01 (#4432) and answered the
review's open questions:
- the illness sync to Intervals.icu is allowed with the sync bounds;
- there is no daily cap on deletes or archives;
- body values, skinfolds and feedback stay excluded.

This revision folds in the Fable design review of #4433 (GO with required
changes).

## Goals / Non-Goals

**Goals**

- The four capabilities and the illness sync, for the full scope only.
- Each one explicit, receipted, pushed, and undoable where the app's undo is.
- A restored item is never deleted remotely by a later sync.

**Non-Goals**

- No change to `read`, `read_write` or the in-app Coach.
- None of the following over MCP:
  - deleting body entries, skinfolds or activity feedback;
  - deleting zones or sessions;
  - the product clean-up;
  - a full resync;
  - Wahoo workout writes;
  - sync-conflict resolution;
  - profile, zone or equipment writes;
  - the local data purge;
  - MCP credential management.

## Decisions

1. **An allowlist of (tool, action) pairs (review 1).** `MCP_FULL_DELETES`
   names each allowed removing spelling exactly:

   | Tool | Allowed removing spelling | Kind |
   |---|---|---|
   | `apply_training_changes`, `apply_training_patch` | change `action` `delete` on a planned unit | plan unit |
   | `manage_training_templates` | `action` `archive` | library entry |
   | `update_training_plan` | `status` `archived` | plan |
   | `delete_nutrition_entry` | (the tool) | meal |
   | `delete_nutrition_template` | (the tool) | meal template |
   | `delete_competition` | (the tool) | competition |

   Every other removing spelling stays denied for every MCP scope, for example:
   - a hard plan `delete` on `update_training_plan`;
   - a template `delete`;
   - aliases such as `archiviert`, `remove` or `cancel`-to-delete;
   - `forget` and `cleanup`;
   - `replace: true` on body, zones or skinfolds.

   A matrix test runs every pair and every removing alias found in the gate
   (`_REMOVING_ACTIONS`, `_ARCHIVED_STATUSES`, the delete tools) against
   `read`, `read_write` and `full`. Only the named pairs pass, and only for
   `full`; a new tool or spelling is denied by default. The three delete tools
   get `MCP_FULL`.
2. **One undo mechanism per kind (review 2, 6).**

   | Kind | Undo mechanism | Restores |
   |---|---|---|
   | plan unit, library entry, plan | the MCP snapshot (`mcp_snapshots`, #4419) | the row, its `remote_links`, and removes the tombstone and the deletion label |
   | competition | the MCP snapshot, extended to competitions | the row, its `remote_links`/`intervals_event_id`, and removes the tombstone label (`tombstone_label`) |
   | meal, meal template | the MCP snapshot, extended to `nutrition_logs` and meal templates | the row (no remote link) |

   - The whole-turn undo of a turn with a snapshot restores ONLY from the
     snapshot, and skips the change-history entries of that call, so nothing
     is applied twice.
   - A single undo of such an entry refuses, as in E2.
   - The removed rows are counted from the snapshot's before/after diff inside
     the call's transaction. The receipt and the push carry these counts.
3. **No daily cap on deletes (athlete b).** There is no record cap for deletes
   and archives. Protection comes from:
   - an own MCP turn per deleting or archiving call, closed before and after;
   - the snapshot, refused before any write when it is too large or fails
     (2 MiB per call, 4 MiB per turn);
   - the all-or-nothing undo;
   - the immediate push with counts;
   - the domain budgets of #4401, which still apply.
4. **Delete plus sync (review 3).** A later sync can carry a deletion that an
   MCP delete caused remotely.
   - The receipt and the push of that sync name how many of its carried
     deletions come from MCP deletes, and from which turns.
   - Undoing an MCP delete turn after such a sync restores the rows as
     unlinked and pending: the remote links are cleared and the sync state is
     set pending. The next sync then re-creates them remotely instead of
     refusing for good.
   - The undo receipt says so.
5. **Competition full-manifest sync (review 4).** `sync_competitions` over MCP
   sends the complete manifest, races beyond 28 days included. It refuses with
   app guidance while any competition is in `conflict`. There is no silent
   keep-local conflict resolution. The deletion limit stays at 14, and the
   remote cap at 4 per 24 hours.
6. **Plan syncs and Garmin pushes without the window.** `mcp_sync_bounds`
   drops the today-to-+28-days check for a full credential. These stay:
   - the `created` and `selected` scopes (`all_pending` and `repair` denied);
   - 14 Intervals.icu deletions and 7 Garmin removals per sync;
   - own linked workouts only for a Garmin removal;
   - server-added leftovers and orphans carried nearest first, the rest in
     `left_for_app` (#4430);
   - the 4 + 4 caps and the counts.
7. **Illness actions (review 5).** Only the full scope may name
   `illness_action`, on these calls:
   - `override` on a plan write that produces a blocking `illness_hard`
     finding;
   - `end` on `save_checkin`, when the reported illness ends on or before the
     check-in day;
   - `shorten` on `save_checkin`, when the illness's end date moves earlier
     but stays after the check-in day. The illness stays reported until the
     new end;
   - `end_pause` on `apply_adaptive_replan`, for a preview that ends an
     approved illness pause;
   - `approve_return` on `apply_adaptive_replan`, for a preview that approves
     a pending illness-return stage.

   Rules:
   - The server derives the effect from the stored before and after state
     inside the call's transaction. It refuses, and rolls back, a missing
     `illness_action`, one that does not match the derived effect, or one with
     no illness effect (`illness_action_mismatch`). Without the argument the
     refusals are unchanged (`illness_hard`, `illness_clear_denied`,
     `illness_return_denied`).
   - One shared cap: 3 illness actions per rolling 24 hours, reserved before
     the call and never refunded.
   - Every action sends an `mcp_action` push naming the action and the dates,
     for example "Über MCP: Krankheit beendet (12.–15.12.)". Its change
     history carries `mcp:<id>`.
   - The receipt notes when an illness pause that is already synced to
     Intervals.icu is affected (review 9).
8. **Illness sync to Intervals.icu (athlete a).** `apply_adaptive_replan` with
   `sync_illness_to_intervals` is allowed for the full scope as a remote sync,
   with the same bounds:
   - a `created` or `selected` scope;
   - the 14-deletion limit;
   - the remote cap of 4 per 24 hours, reserved before the call and never
     refunded.

   A push names the action and the dates. A test covers it.
9. **The MCP card (review 7).** "Änderungen über MCP" lists every undoable
   destructive turn within the snapshot retention (30 days, newest 3 always
   kept), not only the last 10.
10. **Evening digest (review 10).** On a day with any destructive MCP action,
    one evening push summarises the counts per kind and links to the MCP card
    with its revoke action. The immediate pushes stay.
11. **AGENTS.md (review 8).** The named exception is rewritten word-neutrally:
    - a read_write MCP credential replaces the stored message for budgeted
      local writes and the #3403/#3559 body push;
    - a full one (#4402, #4432), bound to one client, also for planning bulk,
      whole plans, named approvals, named deletes and archives, named illness
      actions and capped Intervals.icu/Garmin syncs;
    - never body, skinfold, feedback, zone or session deletes, the product
      clean-up, conflict resolution, a full resync or other syncs;
    - read credentials never write.

    It keeps the remote-write, replan and Remote Control references.
12. **Docs (review 11).** `docs/setup.md` lists the new capabilities, their
    caps and the conditions for a full credential. It explains that an
    archived never-synced library template is purged after 30 days (#3141),
    while the MCP snapshot of its archiving is kept 30 days: an undo after the
    purge restores it from the snapshot.

## Risks / Trade-offs

- **Unlimited deletes.** A stolen bound token or a prompt injection can delete
  or archive any number of the named records in a day.

  Mitigations:
  - an own turn and a snapshot per call;
  - all-or-nothing undo;
  - an immediate push with counts and an evening digest with a revoke link;
  - the /32 binding;
  - the excluded kinds.

  Residual: the athlete must notice and undo, and remote deletions are
  reversed only by re-creation on the next sync (decision 4).
- **Illness actions** lift the illness block. They are explicit, server-checked
  against their effect, capped at 3 a day and pushed with dates.
- **Syncs without the window** can send many future units. The plan-sync
  owner's limits, the 4 syncs a day and the counts in the receipt bound them.

## Migration Plan

There is no schema change. The changes apply only to an existing full
credential. Rollback: revoke the full credential, or deploy the earlier
release.

## Open Questions

None. The athlete answered (a), (b) and (c) on 2026-12-01.
