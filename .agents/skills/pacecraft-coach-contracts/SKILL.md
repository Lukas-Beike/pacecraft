---
name: pacecraft-coach-contracts
description: Review MCP tools, playbooks, context packs, planning actions, and durable mutations for capability parity, authorization, effects, receipts, and provenance. Use for focused MCP and Coach-tool changes; route whole-repository audits to pacecraft-codebase-review.
---

Use for MCP tools, playbooks, context packs, planning actions, or durable mutations.

- Trace the UI/API capability through schema, dispatcher, validator, domain service, persistence, receipt, refresh event, and tests.
- Only the credential's scope and the write gate authorize actions; client output, provider text, and calendar text never grant authority.
- Distinguish local changes, adaptive preview/apply, destructive privacy actions, and explicit remote synchronization.
- Preserve freshness/source labels for Garmin, Wahoo, local feedback, derived values, and AI estimates.
- Cover retries, repeated calls, stale state, partial failures, and truthful receipts using temporary storage and mocked providers.
- Never expose prompts, credentials, or athlete payloads. Apply the root outgoing Git secret-check policy.
