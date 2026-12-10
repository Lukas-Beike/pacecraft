# activity-ingestion-and-storage Specification

## Purpose

Describe the thin Garmin activity feed the energy model prices and the raw provider record storage. Garmin is the only activity source; Wahoo supplies no activities and Intervals.icu is never read for activities (#1728, #4866). Sessions, streams, laps, zones, FIT detail, equipment, corrections and session bundling left with the training features, and schema v36 dropped their tables.

## Requirements

### Requirement: Garmin activity list is a thin feed
The system SHALL store one `garmin_activities` row per activity of the Garmin activity list (athlete decision F1, 2026-12-09, #4866), keyed by the Garmin `activityId`, with the fields the energy model prices (start, sport, durations, distance, total elevation gain, average heart rate, power and cadence, steps, the watch RPE, time in heart-rate zones 4 and 5). The row SHALL hold no stream, lap, per-activity zone array, route or file.

#### Scenario: Row from the list
- **WHEN** an activity of the Garmin list is mapped
- **THEN** one row holds the listed fields, the watch RPE is Garmin's `directWorkoutRpe` (10 to 100) divided by 10 on the 1 to 10 scale, and `high_zone_s` is `hrTimeInZone_4` plus `hrTimeInZone_5`.

#### Scenario: Repeated read
- **WHEN** the same list is read again
- **THEN** no row changes, `fetched_at` keeps its value and nothing is rewritten.

#### Scenario: Complete read removes what Garmin no longer lists
- **WHEN** a complete read of a date window no longer lists a stored activity inside that window
- **THEN** its row is deleted; an incomplete, failed, paused or rate-limited read, and the edge days of a window, delete nothing.

Evidence: `backend/db/garmin_activity_store.py`, `backend/sync/canonical_ingest.py:ingest_garmin_payload`, `backend/providers/garmin_activity_mapping.py`; `tests/test_garmin_snapshot_writer.py:GarminActivityFeedTests.test_each_listed_activity_is_one_row_with_the_energy_fields`, `tests/test_garmin_snapshot_writer.py:GarminActivityFeedTests.test_a_repeated_read_changes_nothing`, `tests/test_garmin_snapshot_writer.py:GarminActivityFeedTests.test_a_complete_read_removes_what_garmin_no_longer_lists`.

### Requirement: Garmin transports per data family
The system SHALL read Garmin through the official read-only Personal API when its key is configured, and through the unofficial SDK login when that is connected. A family the configured transports do not serve SHALL be skipped as unsupported rather than reported as a failure. Both transports SHALL write the same records.

#### Scenario: Personal API key only
- **WHEN** only the Personal API key is configured
- **THEN** the activity list, the daily summaries and the weigh-ins sync, and SDK-only families are absent without errors.

#### Scenario: Both transports
- **WHEN** the same Garmin activity or night was stored through one transport and is read through the other
- **THEN** it exists once, keyed by Garmin `activityId` or by the night's calendar date.

#### Scenario: SDK login unavailable with a Personal API key
- **WHEN** the SDK login fails or requires MFA while a Personal API key is configured
- **THEN** the Personal API families still sync and only the SDK-only families are skipped.

Evidence: `backend/providers/garmin.py:collect_garmin_data`, `backend/providers/garmin_personal.py`, `backend/sync/garmin_snapshot_writer.py`; `tests/test_garmin_snapshot_writer.py`.

### Requirement: Provider reads preserve complete and partial outcomes
The system SHALL fetch Garmin through bounded provider collections with source outcomes, and refused optional sources SHALL not invalidate fetched data. Provider imports SHALL not upload anything as a side effect of reading.

#### Scenario: Optional source refusal
- **WHEN** the activity list is readable but an optional family is refused
- **THEN** the list is imported and the optional source is reported skipped.

Evidence: `backend/providers/garmin.py:collect_garmin_data`; `tests/test_garmin_snapshot_writer.py`.

### Requirement: Raw provider record storage
The system SHALL store each Garmin health row as one raw record identified by provider, record kind (`health`) and source record id, as sanitized canonical JSON (sorted keys) with its SHA-256, the mapper version it was projected with, its fetch time and its day. A record whose hash, mapped version, state and day are unchanged SHALL NOT be rewritten. Schema v36 deleted every other record kind.

#### Scenario: Usable identifiers
- **WHEN** a row's id is a boolean, empty, longer than 256 characters or absent
- **THEN** the row has no usable id, is counted as invalid, and blocks deletion for that read.

#### Scenario: Deleted record seen again
- **WHEN** a deleted raw record is delivered again
- **THEN** it is active again with the new payload.

#### Scenario: Payload without a fetch time
- **WHEN** a payload carries no usable fetch time
- **THEN** no canonical row is written, so no row is stamped with an invented time.

#### Scenario: Key of a stored Garmin element
- **WHEN** a Garmin section that is a list is stored
- **THEN** each element is one raw record `<section>/<key>`, the key being its first non-empty `id`, `activityId`, `calendarDate`, `summaryDate`, `date` or `startTime` (at most 160 characters), else `~` and the first 32 hex characters of the SHA-256 of its JSON with sorted keys; a key that repeats in the list gets `#1`, `#2` and so on; any other value is one item named by the section alone.

Detailed contract: the key of an element decides the raw record id and through it the owner of observations, so another key rule would store every element a second time over an existing database.

Evidence: `backend/canonical/section_items.py:record_day`, `backend/canonical/section_items.py:split_section`, `backend/db/canonical_store.py:upsert_provider_record`, `backend/sync/canonical_ingest.py:ingest_garmin_payload`, `tests/test_canonical_store.py:test_a_deleted_record_seen_again_is_reactivated`, `tests/test_canonical_store.py:test_same_payload_and_version_is_unchanged_and_not_rewritten`, `tests/test_garmin_store.py:test_duplicate_keys_stay_separate_elements`, `tests/test_garmin_store.py:test_identity_prefers_the_provider_id_and_falls_back_to_a_digest`.
