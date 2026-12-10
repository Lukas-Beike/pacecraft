# Pacecraft behavior specifications

The specifications describe the application as it is: a private nutrition, body
and energy app (Pacecraft-lite, #4866) with its platform. The baseline once
covered 30 capabilities at version 1.13.22; the training capabilities left with
the training features, and the index below is current. Each requirement cites
current code and existing tests; citations alone do not mean every scenario was
executed. The [coverage ledger](COVERAGE.md) is a frozen snapshot of that old
baseline.

Use these contracts alongside current source, tests and repository instructions.
When behavior changes, update the affected requirement/scenarios and evidence in
the same change. Specifications do not authorize athlete-data mutations or remote
writes. [Local CLI and maintenance instructions](../docs/openspec.md)
are in the docs.

## Capability index

| Capability | Contract |
| --- | --- |
| [coach-context-and-provenance](specs/coach-context-and-provenance/spec.md) | Local authority, bounded context, source labels and current-data reads |
| [coach-tool-authority](specs/coach-tool-authority/spec.md) | Tool catalog, credential-scope write gate, impact checks and receipts |
| [athlete-profile-and-checkins](specs/athlete-profile-and-checkins/spec.md) | Profile, athlete-local days and body entries (the name predates the removal of check-ins) |
| [change-history-and-undo](specs/change-history-and-undo/spec.md) | Bounded local history, optimistic restore and complete-turn undo |
| [sync-jobs-and-scheduling](specs/sync-jobs-and-scheduling/spec.md) | Queue, Garmin cadence/windows, retries and historical work |
| [provider-connections](specs/provider-connections/spec.md) | Garmin, Wahoo, Intervals.icu (read-only calendar), Yazio, credential lifecycle |
| [provider-normalization-and-provenance](specs/provider-normalization-and-provenance/spec.md) | Canonical fields/units/dates, source labels and reprojection |
| [activity-ingestion-and-storage](specs/activity-ingestion-and-storage/spec.md) | The thin Garmin activity feed and raw provider record storage |
| [performance-and-readiness](specs/performance-and-readiness/spec.md) | Energy model inputs (session cost, planned sessions, key and hard days), body history, method cards M11 to M13 |
| [nutrition-diary-and-targets](specs/nutrition-diary-and-targets/spec.md) | Local consumption, nutrient completeness, energy and body history |
| [food-catalog-and-meal-library](specs/food-catalog-and-meal-library/spec.md) | Food lookup/mirrors, products, portions and frozen reusable meals |
| [nutrition-provider-sync](specs/nutrition-provider-sync/spec.md) | Nutrition stays local; scoped Garmin read refresh |
| [nutrition-photo-analysis](specs/nutrition-photo-analysis/spec.md) | Transient label candidates, bounded images and barcode capture |
| [web-pwa-and-accessibility](specs/web-pwa-and-accessibility/spec.md) | Mobile shell, safe content, offline assets and accessible interactions |
| [mcp-desktop-interface](specs/mcp-desktop-interface/spec.md) | Private-network MCP endpoint, Lesend and Schreibend credentials, context packs, skills and guarded writes |
| [view-refresh-and-client-state](specs/view-refresh-and-client-state/spec.md) | Device reads, session epochs, scoped refresh and background updates |
| [notifications](specs/notifications/spec.md) | Privacy-conscious client notifications (provider problem, server backup, MCP action) |
| [authentication-and-http](specs/authentication-and-http/spec.md) | Sessions, CSRF, rate/body limits and safe HTTP contracts |
| [encrypted-storage-and-migrations](specs/encrypted-storage-and-migrations/spec.md) | SQLCipher, atomic transactions and the upgrade contract from the v26 baseline to v36 |
| [backup-restore-and-privacy](specs/backup-restore-and-privacy/spec.md) | Consistent exports, validated restore, recovery and explicit erasure |
| [runtime-and-configuration](specs/runtime-and-configuration/spec.md) | Secure composition/startup, maintenance, readiness/events and shutdown |
| [diagnostics-and-observability](specs/diagnostics-and-observability/spec.md) | Redacted bounded capture, local reports, logs and safe correlation |
| [build-release-and-deployment](specs/build-release-and-deployment/spec.md) | Pinned standalone runtime, protected immutable delivery and signed digests |
| [isolated-test-execution](specs/isolated-test-execution/spec.md) | Focused and complete test selection, isolated browser and SQLCipher runs |
| [developer-quality-gates](specs/developer-quality-gates/spec.md) | Pre-push secret scan and quality ratchet, coverage floor, test shards and changed-test selection, backend layering, documented versions |

## Coverage and changes

- [Coverage, executed checks and explicit gaps](COVERAGE.md)
- [Complete Coach tool-to-requirement map](COACH_TOOLS.md)
- Change artifacts live under `changes/`; after `archive` synchronizes the
  reviewed specs, the archived folder is deleted and git history keeps it.

The baseline is comprehensive at capability/surface level. It is not a line-by-line
application audit, a guarantee of live provider behavior or an executed full
browser/permission matrix. Known implementation differences and uncertain intent
are kept in the coverage ledger rather than invented as desired requirements.
