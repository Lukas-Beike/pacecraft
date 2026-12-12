# Canonical data model

Every provider speaks its own vocabulary. Fuelcraft maps all of it once, at the edge, into provider-neutral records, and every reader (API, UI, Coach, derived metrics) works on those records only. The field-by-field reference is the [canonical field map](canonical-field-map.md); this page explains how the pieces fit together.

## Provider-neutral records

- The vocabulary lives in `backend/canonical/` (standard library only): sports, environments, metric kinds, units, provider ids, record states.
- A **provider record** keeps the raw payload exactly as received, tagged with the provider and the mapper version that projected it. Since schema v36 only Garmin health records are kept.
- An **observation** is one dated value of a metric kind (weight, body fat, resting heart rate, sleep duration, steps, ...) with a unit, a measurement context and a period.
- An **activity** is one row of the thin `garmin_activities` feed: the summary of a Garmin activity (sport, durations, distance, ascent, average heart rate and power, the watch RPE, time in heart-rate zones 4 and 5) that the energy model prices. It has no streams, laps or per-activity zones.
- Sports are stored as `sport` plus `environment` (for example `ride` + `virtual`).

## Provenance and precedence

Each observation carries its provider, source kind, observation time and retrieval time. The current weight and body fat follow one rule (`backend/athlete/body_records.py`): a value the athlete entered leads, then Garmin's copy, with age limits and plausibility bounds. Values from other sources stay visible as labelled alternatives; they are never averaged.

## Raw payload replay

Raw provider records are stored, so a mapper fix does not need a new download. Every provider record remembers its `mapper_version`; when the code's version is ahead, a background backfill re-projects the stored raw data into the canonical tables, and retires observations a newer mapper no longer emits (they stay stored, but are no longer served). Reads come from the canonical tables once the first backfill has completed. Activities are not replayed: the activity list is read again from Garmin.

## Derived records

Values the app computes itself are not stored as provider data: the energy model (session cost, adaptive expenditure, body composition and resting energy; methods M11 to M13) is computed from the diary, the observations, the profile, the `garmin_activities` rows and the Intervals.icu calendar window. The methods and their evidence are in [energy methods](performance-methods/README.md).

## Related documents

- [Canonical field map](canonical-field-map.md): every mapper, field and enum member.
- [Schema history](schema-history.md): when each canonical table arrived and which left in v36.
- [Synchronization and jobs](synchronization.md) and [operations](operations.md): backfills and diagnostics.
