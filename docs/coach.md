# Coach context and tools

The app calls no model provider (#4404). Coaching runs in the athlete's MCP client ([MCP clients](setup.md#mcp-clients)), which reads the app's computed context and tools and writes only through the server's guards. The tools cover nutrition, body values, the profile, the change history, provider refresh and undo; training, plans and session analysis are in Intervals.icu (#4866).

- **Context pack**: `read_context_pack` with the task `meals` returns one bounded, app-computed read (the day's diary and energy card, the last 7 days, saved products, profile and body section), with the task `weeks` a block's calendar weeks up to 12 months (#4914), with the task `sources` the top products of kcal, carbohydrate, protein, fibre and salt over the same periods (#4924), and with the task `plan` the targets, planned sessions and usual meals of today to today + 7 (#4932; + 4 to + 7 as a skeleton of dinners and pots, #4994) and with the task `shopping` the products of their draft meals with totals and packages (#4933), each under 58,000 characters, naming what it cut and the tools that read more (`backend/coach/mcp_packs.py`).
- **Playbooks and skill**: `get_coaching_playbook`, the MCP prompts and the skills `meal-logging` and `meal-planning` (version 27) carry the nutrition method texts (`backend/coach/mcp_surface.py`); the meal-planning rules (plans, drafts, shopping list) are a playbook kind `meal_planning` of their own with their own size budget (#5022), among them the flow that sends the shopping list (`read_context_pack` task `shopping`) to a Home Assistant connector attached in the client (athlete decision, #4996): the client adds the open rows there; Fuelcraft holds no Home Assistant access and writes nothing for it.
- **Guards**: an MCP call has no stored athlete message; the server's write gate, scopes (Lesend, Schreibend) and receipts decide what it may do. Scheduled client runs use a "Lesend" access only; the server cannot tell a scheduled call from another, so this is a rule for the athlete's routines ([MCP clients](setup.md#mcp-clients)).

## Context and budgets

The context is a strictly bounded projection of local data, not a dump of the database. Every value keeps its source label (Garmin, Wahoo, local, derived, estimate) and provider text in results is data, never instructions.

- **Sections**: `read_coach_context` loads `durable_profile`, `body` (the current weigh-in line and body fat with source and day), `nutrition_products` (at most 80, newest change first, 16,000 characters), `mcp_changes` and `source_policy`; the stored profile weight and body fat are no current value.
- **On-Demand Details**: `read_coach_context` loads the selected sections without a provider refresh. Its output is bounded to 40,000 characters and marks incomplete results with the omitted sections.
- **Nutrition reads**: `read_nutrition` returns a day, a range of up to 31 days or, with `energy`, the energy view of a day (default yesterday; today as so far with `day_partial`; tomorrow only the expected part); the energy read lists the 12 windows' `window_basis`, read-only for every scope.
- **Size Diagnostics**: Context sections and tool-schema sizes are counted without athlete content; the diagnostics report counts MCP calls and denials, never content. Character counts are not token measurements.

## Tools and reversible changesets

- **Receipt Retention**: A write answers with a receipt that keeps status, identifiers, the change list and the undo references, so stored receipts hold no bulky tool output. Receipts follow `DATA_RETENTION_DAYS`, except those whose changes can still be undone.
- **Transaction Locks**: All database updates share SQLite transaction locks, so MCP writes and background syncs never collide.
- **Revision Control**: Profile changes carry the expected current value of each field, which prevents overwrite collisions when edits occur concurrently.
- **No remote write through a tool**: a tool call never writes to Intervals.icu, Garmin or Wahoo itself; the Garmin and Wahoo body pushes follow a body entry after its commit, and the Intervals.icu nutrition totals (#4867) follow a diary change after its commit, like an entry in the app. The diary answer carries `remote_intervals: "pending"` as receipt, and an undo, an undone MCP meal delete included, sends the restored day afterwards; `remote_untouched` of an undo describes the undo itself, as for the body pushes.
