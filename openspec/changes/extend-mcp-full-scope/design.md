## Context

The full scope (#4402, merged as E1 #4415, E2 #4419, E3 #4422, plus #4428 and
#4430) runs planning bulk changes, whole plans, a named approval, bounded syncs
and a refresh, all bound to one client, under the write lock, with the
authority re-read from the store. It still excludes deletes and archives
(except the superseded plan inside a replace), every illness decision,
competition syncs beyond 28 days and syncs outside today to +28 days. The
athlete reversed those four exclusions on 2026-12-01 (#4432). The safeguards in
the issue stay.

## Goals / Non-Goals

**Goals**

- The four capabilities, for the full scope only.
- Every one of them explicit, capped, receipted, pushed and undoable where the
  app's undo is.

**Non-Goals**

- No change to `read`, `read_write` or the in-app Coach.
- No full resync, Wahoo workout write, conflict resolution, profile, zone or
  equipment write, local data purge, or MCP credential management over MCP.

## Decisions

1. **Which deletes and archives.** `MCP_FULL_ALLOWED` gains the kind DELETE,
   only for these tool and action pairs; any other removing call stays denied:
   - plan units: the removing actions of `apply_training_changes` and
     `apply_training_patch`;
   - library entries: the archive action of `manage_training_templates`;
   - plans: `update_training_plan` with an archived status;
   - meals: `delete_nutrition_entry`;
   - meal templates: `delete_nutrition_template`;
   - competitions: `delete_competition`.

   These delete tools get `MCP_FULL`:
   - `delete_nutrition_entry`;
   - `delete_nutrition_template`;
   - `delete_competition`.

   These stay denied:
   - `delete_body_entry` and `delete_skinfolds`: they would also delete the
     day's Garmin entry (#3403);
   - `delete_zones`;
   - `delete_activity_session` and `delete_activity_feedback`;
   - the nutrition product clean-up.

   The deny matrix test is extended by name, and a new tool stays denied by
   default.
2. **Delete safeguards.**
   - Each deleting or archiving call runs in its own MCP turn, closed before
     and after, like a bulk call (#4419).
   - A snapshot of every row the call removes or archives is stored first,
     under `mcp_snapshot:<turn>`. The kinds are plan units, library entries,
     plans, nutrition logs, meal templates and competitions, with their
     tombstones.
   - Limits as before: 2 MiB per call and 4 MiB per turn, kept 30 days with
     the newest 3. A call whose snapshot is too large or fails is refused.
   - The undo restores from the snapshot all-or-nothing, and refuses when a row
     changed since.
   - Cap: 10 deleted or archived records per rolling 24 hours, counted per
     record and reserved before the call. A call over the cap is denied as a
     whole.
   - The receipt and an `mcp_action` push name the counts.
   - A removed competition or unit that is already synced remotely is deleted
     remotely only by a later sync, which counts against the sync caps and the
     deletion limits. Removing a meal writes nothing remotely.
3. **Illness actions.** A new argument `illness_action` is offered only to the
   full scope, on these tools:
   - `override` on a plan write that produces a blocking `illness_hard`
     finding. `illness_confirmation` returns `True` for that call only.
   - `end` or `shorten` on `save_checkin`, when the check-in ends or shortens
     an illness the plan guard reads as reported. Without the argument it is
     refused as today (`illness_clear_denied`).
   - `end_pause` or `approve_return` on `apply_adaptive_replan`, for a preview
     that ends an approved illness pause or approves a pending illness-return
     stage. Without the argument it is refused as today
     (`illness_return_denied`).

   Each action is capped at 3 per rolling 24 hours, reserved before the call.
   It always sends a push, for example "Über MCP: Krankheit beendet", and its
   change history carries the `mcp:<id>` source. The argument never widens
   anything else. The illness sync to Intervals.icu (`sync_illness_to_intervals`)
   stays locked. *Review point.*
4. **Competition sync without the window.** `sync_competitions` sends the
   complete manifest, so `mark_competitions_authoritative` and the reconciler
   keep working (#4430). The rules that stay:
   - the remote deletions in the manifest are limited to 14;
   - the remote cap is 4 per 24 hours;
   - the receipt and push carry the counts.
5. **Plan syncs and Garmin pushes without the window.**
   `mcp_sync_bounds` drops the today-to-+28-days check for a full credential.
   Kept:
   - the scopes `created` and `selected` only (`all_pending` and `repair` stay
     denied);
   - 14 Intervals.icu deletions and 7 Garmin removals per sync;
   - own linked workouts only for a Garmin removal.

   The server-added leftovers and orphans are carried nearest first up to the
   limits; the rest stays for the app (`left_for_app`, #4430). A client that
   names more deletions than the limit is refused. Every new or changed unit
   counts against the plan-sync owner's own limits.
6. **AGENTS.md.** The named exception is rewritten word-neutrally:
   - a read_write MCP credential replaces the stored message for budgeted
     local writes and the #3403/#3559 body push;
   - a full one (#4402, #4432), bound to one client and capped, also for
     planning bulk, whole plans, named approvals, named deletes, archives and
     illness actions, and Intervals.icu and Garmin syncs;
   - never body, zone or session deletes, a full resync, conflict resolution
     or other syncs;
   - read credentials never write.

   It keeps covering the remote-write and replan bullets and the Remote Control
   path.
7. **Docs.** `docs/setup.md` lists the new capabilities and their caps. It
   repeats the conditions for a full credential (pinned client, fixed IP, no
   socket or host mounts, egress allowlist, two-factor login), now that the
   scope can delete, end an illness and sync without a window.

## Risks / Trade-offs

- **Prompt injection or a stolen bound token** can now:
  - delete or archive up to 10 records a day;
  - end an illness up to 3 times a day;
  - sync far-future plans.

  Mitigations:
  - the explicit `illness_action` argument;
  - the caps;
  - the always-on push;
  - snapshots and all-or-nothing undo;
  - the /32 binding;
  - the excluded record kinds.

  Residual: a remote deletion by a later sync is not reversed by undo.
- **Ending an illness lifts the illness block on hard sessions.** It is capped,
  pushed and receipted, and the athlete can restore the illness in the app.
- **Syncs without the window can send many future units.** The plan-sync
  owner's limits and the 4 daily syncs bound them, and the receipt counts them.

## Migration Plan

There is no schema change. The changes apply only to an existing full
credential; `read` and `read_write` are unchanged. Rollback: revoke the full
credential, or deploy the earlier release.

## Open Questions

- Should the illness sync to Intervals.icu stay locked (decision 3)?
- Is a delete cap of 10 records per 24 hours right?
- Should `delete_body_entry`, `delete_skinfolds` and `delete_activity_feedback`
  stay excluded, or does the athlete want them too?
