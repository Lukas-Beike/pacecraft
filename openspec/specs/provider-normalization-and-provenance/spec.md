# provider-normalization-and-provenance Specification

## Purpose

Describe canonical interpretation of provider fields, units, dates, origins, source precedence, corrections, and the limits of current canonical coverage. Garmin is the data provider (activity list, health and body values); Wahoo supplies the profile weight only for comparison and takes one weight write; Intervals.icu is never a source of athlete data (#1728): its calendar is read only for planned sessions of the energy model, and rows of a database restored from a release before 2.0.0 are not replayed. Sessions, thresholds, zones, equipment, readiness, load and the Wahoo activity mappers left with the training features (#4866). The field-by-field map is `docs/canonical-field-map.md`.

## Requirements

### Requirement: Validated canonical values and provenance
The system SHALL map provider data into validated activity records and observations with provider, source kind, source-record identity, retrieval time, metric unit, optional observation time, sport, and recording origin. Invalid required identity or time SHALL drop a record with a structured issue; invalid optional measurements SHALL become unknown with a mapping issue instead of a guessed value.

#### Scenario: Sparse activity
- **WHEN** an activity has a usable identity and start but lacks an optional metric
- **THEN** the record is kept and the metric is unknown.

#### Scenario: Decimal text
- **WHEN** a provider value arrives as text
- **THEN** activity and health values accept dot-decimal text only; Garmin weight and body fat and the reported sleep duration also accept a comma as the decimal mark.

Evidence: `backend/canonical/records.py`, `backend/canonical/validation.py`, `backend/canonical/decimal_text.py`; `tests/test_canonical_records.py`, `tests/test_canonical_decimal_text.py`, `tests/test_canonical_mapping.py`.

### Requirement: Normative field map and mapper versions
The system SHALL keep `docs/canonical-field-map.md` as the normative field map of every provider mapper: provider keys, alias order, unit conversions, bounds, zero rules and the orders that decide a result. A change to what a mapper emits SHALL change the map in the same change and raise the `MAPPER_VERSION` that replays the mapped records.

#### Scenario: Mapper change
- **WHEN** a mapper changes the canonical records it emits for a stored payload
- **THEN** its `MAPPER_VERSION` rises, the map states the new version, and the documentation test fails otherwise.

#### Scenario: Export-only builders
- **WHEN** a module builds export payloads and nothing it builds is stored and replayed
- **THEN** it needs no mapper version.

Evidence: `backend/providers/canonical_plans.py:current_mapper_versions`; `tests/test_canonical_field_map_doc.py`, `tests/test_canonical_plans.py`.

### Requirement: Provider-aware time and sport normalization
The system SHALL preserve explicit instants, date each Garmin activity on the day it was lived using the UTC offset the provider reports for it and otherwise the active athlete timezone, normalize supported sports and indoor/outdoor/virtual environments, and apply the implemented wall-time DST rules to local timestamps.

#### Scenario: DST overlap or gap
- **WHEN** provider local wall time lies in a DST overlap or spring gap
- **THEN** canonical localization uses the first overlap occurrence or the implemented forward-gap interpretation and retains a valid aware instant.

#### Scenario: Activity recorded abroad
- **WHEN** an athlete with profile zone Europe/Berlin records a run at 06:30 in Tokyo, reported by Garmin (`startTimeLocal` nine hours after `startTimeGMT`)
- **THEN** the activity and its `garmin_activities` row are dated on the Tokyo day at 06:30, not on the previous Berlin day.

#### Scenario: Unknown activity type
- **WHEN** a Garmin activity whose type key is outside the type table is mapped
- **THEN** it is classified from the space-joined type key and activity name by ordered, case-insensitive substring terms; the first matching group wins and no match is `other`.

Evidence: `backend/canonical/local_time.py:zone_offset_minutes`, `backend/providers/garmin_activity_mapping.py:GARMIN_ACTIVITY_TYPES`, `backend/providers/garmin_activity_mapping.py:map_garmin_activities`; `tests/test_canonical_local_time.py`, `tests/test_canonical_sports.py`, `tests/test_garmin_activity_mapping.py:test_only_off_road_runs_are_outdoor_runs`.

### Requirement: One activity duration and cadence meaning
The system SHALL fill the Garmin activity duration by one rule: moving time, else timer time, else elapsed time, and the elapsed time when it is longer for strength. Cadence SHALL be rpm, counting one leg per minute for runs, never steps per minute.

#### Scenario: Strength session
- **WHEN** a Garmin strength session has a moving or timer time shorter than its elapsed time
- **THEN** the activity duration is the elapsed time, so rest between sets counts.

Evidence: `backend/providers/garmin_activity_mapping.py:map_garmin_activities`; `tests/test_garmin_activity_mapping.py`.

### Requirement: Health and body unit normalization
The system SHALL normalize Garmin health and body values to canonical units using supported aliases and plausible bounds. Declared grams, pounds and kilograms SHALL convert to kg and body-fat fractions to percent, with bounded magnitude interpretation only for undeclared units.

#### Scenario: Weight and body fat
- **WHEN** Garmin supplies a weigh-in in grams, pounds or kilograms, or a body-fat fraction
- **THEN** the weight is stored in kg within 30 to 300 kg and the body fat in percent within its bounds; out-of-range values drop with a mapping issue.

#### Scenario: Hydration, intensity minutes and daytime SpO2
- **WHEN** a Garmin daily summary carries hydration, intensity minutes or whole-day SpO2
- **THEN** each becomes its own observation with its unit, and none is written back to Garmin.

Evidence: `backend/providers/garmin_health_mapping.py`; `tests/test_garmin_health_mapping.py`, `tests/test_garmin_weight_merge.py`, `tests/test_garmin_weight_walk.py`.

### Requirement: Correction and reprojection continuity
The system SHALL preserve provider raw-record identity and mapper version, ingest canonical data with the owning provider transaction, and reproject stored records on mapper or timezone changes. Before the first successful canonical backfill, canonical reads SHALL return no values and consumers SHALL report a pending state.

#### Scenario: Retired observation
- **WHEN** a sync or reprojection maps a raw record again and it no longer emits an observation that record owns
- **THEN** the observation is retired: it stays stored and in backups, but no canonical read or context serves it; a later projection that emits it again makes it active.

Evidence: `backend/sync/canonical_ingest.py`, `backend/db/canonical_store.py`; `tests/test_canonical_store.py`.

### Requirement: Provenance and incomplete coverage remain visible
The system SHALL expose source labels, observation dates, retrieval freshness, and missing or unsupported coverage without synthesizing measurements. Canonically mapped Garmin Body Battery and daily values SHALL retain provider-estimate labels and their supported measurement windows.

#### Scenario: Missing evidence
- **WHEN** a value or coverage is missing
- **THEN** the consumer shows it as unknown with its reason, never as zero.

Evidence: `backend/canonical/coverage.py`; `tests/test_canonical_coverage.py`.

### Requirement: Reproducible observation metadata
Canonical observations SHALL round-trip optional method, aggregation, method version, input fingerprint and observation-period metadata. Derived observations MUST supply a method, version and input fingerprint.

#### Scenario: Derived observation
- **WHEN** a derived observation is written without a method, version or input fingerprint
- **THEN** the write is refused.

Evidence: `backend/canonical/records.py`; `tests/test_canonical_observation_metadata.py`.

### Requirement: Metric vocabulary accountability
Every metric kind SHALL have an implemented provider producer or a documented local method and a consumer or explicit export-only retention purpose. Retiring a kind SHALL preserve or migrate stored observations.

#### Scenario: Retired kinds
- **WHEN** a kind left with the training features
- **THEN** it is listed as export-only in the vocabulary, and schema v36 deleted its stored observations by name.

Evidence: `backend/canonical/vocabulary.py`; `tests/test_canonical_vocabulary_accountability.py`, `tests/test_canonical_enum_retirement.py`.

### Requirement: Stored preferred source for body values
The system SHALL keep the stored profile field `preferred_source_body` as data, audited in the change history and saved only with a known provider, but no selection SHALL read it: the source rules alone order the providers, and Körper's weigh-in rule decides the current weight and body fat (#3640).

#### Scenario: Unknown provider
- **WHEN** a profile save names a preferred source that is not a known provider
- **THEN** an explicit save is rejected and a non-strict read clears it.

Evidence: `backend/athlete/profile.py:PREFERRED_SOURCE_FIELDS`; `tests/test_athlete_profile.py:test_preferred_sources_accept_known_providers_only`.

### Requirement: Observation identity, ownership and write rules
The system SHALL store one observation row per natural key `provider|metric|sport|series|(observed_at or observed_on)`, with empty text for absent parts. A write SHALL insert, update in place or leave the row unchanged, and SHALL make a retired row active again. Each provider row SHALL name the raw record that emitted it as its owner.

#### Scenario: Two values with one key in one payload
- **WHEN** one ingest plan maps two observations to the same natural key
- **THEN** a fill-only history value loses to any other section; otherwise the later retrieval wins.

Evidence: `backend/db/canonical_store.py`; `tests/test_canonical_store.py`, `tests/test_sync_observation.py`.

### Requirement: Exact source label strings
Source labels SHALL be these exact strings: `Garmin Connect` and `Wahoo` for providers and `Garmin` in the duplicate view. An observation without a provider SHALL have an empty provider and the label "Lokal" when entered by the athlete.

#### Scenario: Label of a Garmin value
- **WHEN** a Garmin value is shown
- **THEN** its label is `Garmin Connect`.

Evidence: `backend/providers/source_labels.py`; `tests/test_source_labels.py`.

### Requirement: Persisted provider coverage summary
Each Garmin ingest SHALL store, in the transaction of that ingest, a content-free coverage summary under `canonical_coverage:garmin`: activity and observation totals, the counts of the last fetch, mapping issue counts per reason, the observed date range, the fetch times and the mapper versions.

#### Scenario: Coverage after an ingest
- **WHEN** a Garmin refresh completes
- **THEN** the summary reflects that ingest and holds no athlete values.

Evidence: `backend/sync/canonical_coverage_store.py`; `tests/test_canonical_coverage.py`.

### Requirement: Garmin element pruning distinguishes deletion from history
Garmin sections SHALL be stored as one raw record per element (`<section>/<key>`), written only when it changed. A complete read of a day window SHALL delete the stored elements of that window that the answer no longer holds and retire the observations they own on the window's days.

#### Scenario: Element no longer listed
- **WHEN** a complete read of a window no longer holds a stored element
- **THEN** the element is deleted and its observations are retired; an incomplete read deletes nothing.

Evidence: `backend/sync/canonical_ingest.py:ingest_garmin_payload`, `tests/test_garmin_snapshot_writer.py`.
