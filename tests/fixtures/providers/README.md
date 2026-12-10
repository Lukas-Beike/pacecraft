# Synthetic provider wire fixtures

These JSON files show the wire shapes of Garmin Connect and of Intervals.icu
calendar rows, so provider collection and canonical mapping code can be tested
without a live account.

## Provenance and privacy

- Every value is invented. Athlete, activity, event and gear names start with
  `Synthetic`; IDs, dates, distances and metrics are plausible but not taken
  from any real athlete.
- No file holds a credential, token, cookie, password, database key, real
  email address or real device serial.
- Do not replace these files with real provider exports. If a new wire shape
  must be captured, sanitise it by hand, rename every personal value and
  re-check it with the hygiene tests before committing.

## Layout

- `intervals/activities.json`, `events.json`: Intervals.icu calendar rows. The
  activities include timestamps either side of the Europe/Berlin DST
  transitions (2026-03-29 and 2026-10-25).
- `garmin/<section>.json`: one file per collected Garmin section: `activities`,
  `daily_stats` and `weight`. The names match the payload keys written by
  `backend.providers.garmin`.
- `garmin/personal/`: Personal API response shapes whose path or fields differ
  from the SDK section, synthetic values derived from a sanitized probe
  (`activities.json`). A subdirectory: the non-recursive `garmin/*.json` check
  would reject them.

## How the tests use them

- Tests read the files through `load_provider_fixture` in `tests/support.py`.
  Responses are deep copies, so the fixtures on disk are never mutated.
- Keep the files small: one or two representative records per file.
