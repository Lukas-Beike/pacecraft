# Canonical field map

How every provider field reaches the canonical model, read from the code of this repository. It is the normative field map: a mapper output change changes this file in the same PR (and bumps the mapper version, see the provider normalization spec), and a rule that only the code states is a defect of this file. It is the reference for anyone changing a mapper, a reader or a consumer. The canonical model is the one vocabulary (`backend/canonical/`) that all providers are mapped into; everything downstream (sessions, current values, Coach context, planning) reads it instead of provider payloads.

`tests/test_canonical_field_map_doc.py` keeps this file complete: it fails when a mapper names a canonical enum member or builds a canonical record field that its section does not list, when a vocabulary member or a record field is missing, when a documented mapper version differs from `MAPPER_VERSION`, or when the map cites a file that does not exist.

## How to read it

- One section per mapper module, headed with its file name. Each section states the status (`Live`), the mapper version, the inputs, the evidence, a table of canonical field against provider key(s) and a "Not mapped" paragraph.
- Provider keys are written exactly as the code reads them. `a` → `b` is an alias chain: the first key present wins.
- Evidence: **observed** means the key exists in a sanitized real payload (Garmin SDK, Garmin Personal API); **documented** means it is known only from code, SDK or API documentation or a test fixture.
- Rows cite functions and constants by name. Line numbers are not used because they drift.
- Units are the canonical units: seconds, metres, metres per second, watts, beats per minute, kilograms, percent.

## Providers

| Provider | Role | Mappers |
|---|---|---|
| Garmin | Input. The activity list summaries (the thin `garmin_activities` feed), the daily summaries and the weigh-ins. The Personal API (key) serves the families it can; the SDK serves the rest and the body writes. | `garmin_*` modules |
| Wahoo | Connection and the profile weight write only; no activity or threshold is read or mapped. | none |
| Intervals.icu | Read-only calendar window for the energy model (`providers/intervals_calendar.py`, planned units and competition days, no canonical record). Written only by the diary's nutrition totals and the Garmin mirror (`sync/garmin_intervals_mirror.py`, #5132), which copies Garmin values into its own fields without a canonical record. | none |
| Local | Values the athlete enters: weights, body fats and skinfolds. | listed in "Locally derived records" |

## Source precedence for observations

Implemented in `backend/athlete/body_records.py` (the current weight and body fat); `backend/performance/source_policy.py` only names the provider a chart labels as its preferred one (Garmin). Intervals.icu is never a source (athlete decision 2026-11-07). Provider order of the whole canonical model: `PROVIDER_PRECEDENCE` in `backend/canonical/vocabulary.py`.

| Kind | Order (best first) | Bounds | Age limit |
|---|---|---|---|
| `weight` | Körper's weigh-ins (#3640, `backend/athlete/body_records.py`): per day an entry or a profile value of the change history wins, Garmin's copy fills only a day without one, Wahoo's stored profile weight never counts (#3557); the current value is the weigh-in line of the last 28 days on the read day (#3551), labelled "aktuell" | none (validation range 20 to 400 kg) | 90 days |
| `body_fat` | Körper (#3640): the newest skinfold, else an entered value, else Garmin's, each within 90 days (`body_fat_on`) | | 90 days |

- **Preferences.** The stored profile field `preferred_source_body` is kept but read nowhere: since #3640 Körper's weigh-in rule decides the current weight and body fat.
- **Not covered here.** Profile and manual values stay with the caller.

## Time and dates

`backend/canonical/local_time.py`. Providers send either an instant with an offset or naive wall-clock text in the athlete's zone.

- `parse_provider_datetime` accepts ISO text with `T` or one space and an optional `Z` or offset; date-only, empty or malformed text, and text of 10 characters or fewer or longer than 64 after stripping, return None. Naive text is localised by `localize_wall_time`: an ambiguous autumn time takes its first occurrence (summer offset), a non-existent spring time moves forward by the pre-transition offset.
- Aware inputs keep their instant and offset; `local_date(value, zone)` reads the calendar date in a zone.
- An activity carries its own UTC offset (`local_offset_minutes`) when the provider names one: `wall_clock_offset_minutes(local_text, instant)` derives it from the provider's local start text (naive text: difference to the UTC instant rounded to 15 minutes; aware text: its own offset), `zone_offset_minutes` from an IANA zone name; `valid_offset_minutes` accepts whole quarter-hours within ±14 h. `wall_time` then reads the wall clock and the day in that offset, so travel does not move an activity to another day; without an offset the athlete zone applies.
- Observations carry a calendar day `observed_on` (provider day for health data) and an optional instant `observed_at`. How a sleep night is dated is stated in the `garmin_health_mapping.py` sections.

## Canonical record `MetricValue`

A number with its unit. Created through `Observation`, which checks the unit against `MetricKind.unit`.

| Field | Type | Rule |
|---|---|---|
| `value` | float | Finite; bool rejected. Range per kind in `METRIC_BOUNDS` (`backend/canonical/validation.py`). |
| `unit` | text, at most 16 chars | Must equal the kind's canonical unit. |

## Canonical record `MeasurementContext`

How a value was measured; every field is None when the provider does not say. Never guessed from the brand.

| Field | Type | Rule |
|---|---|---|
| `device_model` | text, at most 100 | Trimmed printable; rejected when it contains a serial-like run (8+ hex digits or 6+ digits). |
| `firmware` | text | Short version text. |
| `algorithm` | slug | Lowercase identifier. |
| `sensor` | slug | e.g. `optical_wrist`. |
| `window` | slug | Measurement window. |
| `protocol` | slug | Measurement protocol. |

`identity` is a stable hash of all six fields; `UNKNOWN_CONTEXT` is the all-None context.

## Canonical record `Provenance`

| Field | Type | Rule |
|---|---|---|
| `provider` | `ProviderId` or None | Required for `provider_reported` and `device_measured`; must be None for `athlete_entered`, `ai_estimate` and `profile`; optional for `derived`. |
| `source_kind` | `SourceKind` | Provider-reported, device-measured, derived, AI estimate, athlete-entered or profile. |
| `source_record_id` | text or None | The provider's own record id (activity id, night date, ...). |
| `recorded_by` | `RecordingOrigin` | The device brand or app that recorded the data; differs from `provider` for relayed copies. |
| `retrieved_at` | aware datetime or None | When the app fetched it. |
| `label` | text or None | Display label of the source. |
| `context` | `MeasurementContext` | Defaults to the unknown context. |

## Canonical record `ObservationPeriod`

| Field | Type | Rule |
|---|---|---|
| `start` | aware datetime, stored in UTC | Start of the summarized interval, e.g. the night. |
| `end` | aware datetime, stored in UTC | After `start`; interval at most 366 days. |

## Canonical record `Observation`

One dated metric value (`MetricKind`) with provenance.

| Field | Type | Rule |
|---|---|---|
| `kind` | `MetricKind` | See "Metric kinds". |
| `value` | `MetricValue` | Unit and range checked by kind. |
| `observed_on` | date | Provider day (health) or session local day. |
| `observed_at` | aware datetime or None | Instant when the provider gives one. |
| `provenance` | `Provenance` | |
| `sport` | `Sport` or None | Required by sport-scoped kinds when selecting. |
| `method` | slug or None | Derivation name, e.g. `ctl_minus_atl` (`FORM_METHOD`). |
| `aggregation` | `ObservationAggregation` or None | `sample`, `total`, `mean`, `minimum`, `maximum`. |
| `method_version` | int 1 to 10,000 or None | |
| `input_fingerprint` | SHA-256 hex or None | `fingerprint_inputs` of the derivation inputs. |
| `period` | `ObservationPeriod` or None | Interval the value summarizes. |

A `derived` observation must carry `method`, `method_version` and `input_fingerprint`; `method_version` and `input_fingerprint` require a `method`.

## Canonical record `ExternalRef`

The upstream provider activity a record was copied from (an Intervals.icu copy of a Garmin activity names the Garmin activity id). Used for exact duplicate linking.

| Field | Type | Rule |
|---|---|---|
| `upstream` | `ProviderId` | Provider the activity originates from. |
| `upstream_id` | text, at most 200 | That provider's activity id. |

## Metric kinds (`MetricKind`)

Each kind has exactly one canonical unit (`MetricKind.unit`) and a plausibility range (`METRIC_BOUNDS` in `backend/canonical/validation.py`); an observation outside it is rejected. "Emitted by" lists the modules that construct observations of the kind (provider mappers and the local derivations); "Status" comes from `UNPRODUCED_METRIC_KINDS` and `EXPORT_ONLY_METRIC_KINDS` in `backend/canonical/vocabulary.py`.

| Kind | Unit | Range | Meaning | Emitted by | Status |
|---|---|---|---|---|---|
| `weight` | `kg` | 20 to 400 | Body weight. | `garmin_health_mapping.py`, `body_entry.py` | read |
| `body_fat` | `%` | 1 to 80 | Body-fat share of body weight. | `garmin_health_mapping.py`, `body_entry.py` | read |
| `body_water` | `%` | 20 to 80 | Body-water share of a weigh-in (#4799). | `garmin_health_mapping.py` | read |
| `bone_mass` | `kg` | 0.5 to 15 | Bone mass of a weigh-in (#4799). | `garmin_health_mapping.py` | read |
| `muscle_mass` | `kg` | 5 to 150 | Muscle mass of a weigh-in (#4799). | `garmin_health_mapping.py` | read |
| `visceral_fat` | `rating` | 1 to 59 | Garmin's visceral-fat rating of a weigh-in (#4799). | `garmin_health_mapping.py` | read |
| `metabolic_age` | `years` | 10 to 120 | Garmin's metabolic age of a weigh-in (#4799). | `garmin_health_mapping.py` | read |
| `physique_rating` | `rating` | 1 to 9 | Garmin's physique-rating code of a weigh-in (#4799). | `garmin_health_mapping.py` | read |
| `bmi` | `kg/m2` | 10 to 80 | Body mass index of a weigh-in (#4799). | `garmin_health_mapping.py` | read |
| `ftp` | `W` | 0 to 2,500 | Functional threshold power; the sport field says ride or run (run FTP = running threshold power). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `threshold_hr` | `bpm` | 20 to 250 | Lactate-threshold heart rate (per sport). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `max_hr` | `bpm` | 20 to 250 | Maximum heart rate (per sport). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `resting_hr` | `bpm` | 20 to 250 | Resting heart rate of the day. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `hrv_rmssd` | `ms` | 0 to 500 | Heart-rate variability as RMSSD (overnight). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `hrv_sdnn` | `ms` | 0 to 500 | Heart-rate variability as SDNN. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `hrv_weekly_average` | `ms` | 0 to 500 | Garmin weekly HRV average; only a labelled fallback for RMSSD. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `sleep_duration` | `s` | 0 to 86,400 | Sleep duration of the night. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `sleep_score` | `score` | 0 to 100 | Provider sleep score. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `spo2` | `%` | 50 to 100 | Mean blood-oxygen saturation during the night. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `spo2_lowest` | `%` | 50 to 100 | Lowest blood-oxygen saturation during the night. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `respiration_rate` | `brpm` | 4 to 60 | Mean respiration rate during the night. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `sleeping_hr` | `bpm` | 20 to 250 | Mean heart rate while asleep. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `vo2max` | `ml/kg/min` | 5 to 120 | VO2max estimate (per sport). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `threshold_pace` | `m/s` | 0 to 15 | Threshold running pace as speed. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `body_battery` | `score` | 0 to 100 | Garmin Body Battery level (timed sample). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `readiness` | `score` | 0 to 100 | Provider readiness/training-readiness score. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `ctl` | `load` | 0 to 10,000 | Intervals.icu chronic training load (fitness). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `atl` | `load` | 0 to 10,000 | Intervals.icu acute training load (fatigue). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `training_load` | `load` | 0 to 10,000 | Never produced; retained so a stored value stays readable. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `form` | `load` | -10,000 to 10,000 | Form: CTL minus ATL (reported or derived with method `ctl_minus_atl`). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `eftp` | `W` | 0 to 2,500 | Intervals.icu estimated FTP. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `run_threshold_power` | `W` | 0 to 2,500 | Legacy: run FTP before Garmin health mapper 17; now FTP with sport run. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `daily_energy_total` | `kcal` | 0 to 20,000 | Total energy expenditure of the day. | `garmin_health_mapping.py` | read |
| `daily_energy_active` | `kcal` | 0 to 20,000 | Active energy expenditure of the day. | `garmin_health_mapping.py` | read |
| `daily_wellness_end` | `min` | 1 to 1,440 | Where the day summary's wellness data ends, in minutes after the day's local midnight; 1,440 for a finished day. | `garmin_health_mapping.py` | read |
| `hydration_intake` | `ml` | 0 to 20,000 | Fluid intake of the day, as Garmin's hydration log counts it (#4798). | `garmin_health_mapping.py` | read |
| `hydration_goal` | `ml` | 0 to 20,000 | Garmin's fluid goal of the day (#4798). | `garmin_health_mapping.py` | read |
| `sweat_loss` | `ml` | 0 to 20,000 | Garmin's estimated sweat loss of the day (#4798). | `garmin_health_mapping.py` | read |
| `hydration_activity_intake` | `ml` | 0 to 20,000 | Fluid intake Garmin attributes to activities of the day (#4798). | `garmin_health_mapping.py` | read |
| `intensity_minutes_moderate` | `min` | 0 to 1,440 | Moderate intensity minutes of the day (#4798). | `garmin_health_mapping.py` | read |
| `intensity_minutes_vigorous` | `min` | 0 to 1,440 | Vigorous intensity minutes of the day (#4798). | `garmin_health_mapping.py` | read |
| `intensity_minutes_goal` | `min` | 0 to 10,080 | Garmin's weekly intensity-minute goal (#4798). | `garmin_health_mapping.py` | read |
| `daytime_spo2` | `%` | 50 to 100 | Mean blood-oxygen saturation of the whole-day pulse ox; never the overnight `spo2` (#4798). | `garmin_health_mapping.py` | read |
| `daytime_spo2_lowest` | `%` | 50 to 100 | Lowest saturation of the whole-day pulse ox; never `spo2_lowest` (#4798). | `garmin_health_mapping.py` | read |
| `steps` | `count` | 0 to 200,000 | Step count of the day. | `garmin_health_mapping.py` | read |
| `floors` | `count` | 0 to 1,000 | Floors climbed in the day. | `garmin_health_mapping.py` | read |
| `stress` | `score` | 0 to 100 | Garmin daily physiological stress level. | `garmin_health_mapping.py` | export only: no reader |
| `manual_stress` | `score` | 0 to 100 | The stress level the athlete logged by hand in Garmin Connect, per `calendarDate` of the `manual_stress` section (`get_manual_stress_levels`, the last 7 days, once a day, SDK); provider-reported, no scale beyond these bounds is documented, and 0 is "not logged" (#4801). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `race_prediction_5k` | `s` | 60 to 100,000 | Garmin predicted 5 km time. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `race_prediction_10k` | `s` | 60 to 100,000 | Garmin predicted 10 km time. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `race_prediction_half` | `s` | 60 to 100,000 | Garmin predicted half-marathon time. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `race_prediction_full` | `s` | 60 to 100,000 | Garmin predicted marathon time. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `personal_record_1k` | `s` | 60 to 100,000 | Garmin personal record over 1 km, dated by the record's own day. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `personal_record_5k` | `s` | 60 to 100,000 | Garmin personal record over 5 km. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `personal_record_10k` | `s` | 60 to 100,000 | Garmin personal record over 10 km. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `personal_record_half` | `s` | 60 to 100,000 | Garmin personal record over the half marathon. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `personal_record_full` | `s` | 60 to 100,000 | Garmin personal record over the marathon. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `endurance_score` | `score` | 0 to 20,000 | Garmin endurance score. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `daily_energy_resting` | `kcal` | 0 to 20,000 | Resting energy expenditure of the day. | `garmin_health_mapping.py` | read |
| `body_battery_charged` | `score` | 0 to 500 | Body Battery charged over the day (total). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `body_battery_drained` | `score` | 0 to 500 | Body Battery drained over the day (total). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `acute_load` | `load` | 0 to 100,000 | Garmin acute training load. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `chronic_load` | `load` | 0 to 100,000 | Garmin chronic training load. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `acute_chronic_ratio` | `ratio` | 0 to 100 | Garmin acute:chronic load ratio. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `load_balance_aerobic_low` | `load` | 0 to 100,000 | Garmin load balance, low aerobic: load share. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `load_balance_aerobic_low_target_min` | `load` | 0 to 100,000 | Garmin load balance, low aerobic: target range minimum. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `load_balance_aerobic_low_target_max` | `load` | 0 to 100,000 | Garmin load balance, low aerobic: target range maximum. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `load_balance_aerobic_high` | `load` | 0 to 100,000 | Garmin load balance, high aerobic: load share. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `load_balance_aerobic_high_target_min` | `load` | 0 to 100,000 | Garmin load balance, high aerobic: target range minimum. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `load_balance_aerobic_high_target_max` | `load` | 0 to 100,000 | Garmin load balance, high aerobic: target range maximum. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `load_balance_anaerobic` | `load` | 0 to 100,000 | Garmin load balance, anaerobic: load share. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `load_balance_anaerobic_target_min` | `load` | 0 to 100,000 | Garmin load balance, anaerobic: target range minimum. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `load_balance_anaerobic_target_max` | `load` | 0 to 100,000 | Garmin load balance, anaerobic: target range maximum. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `running_tolerance` | `unknown` | 0 to 100,000 | Garmin running tolerance (score without a known unit). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `endurance_score_group_average` | `score` | 0 to 20,000 | Garmin endurance score, group average. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `endurance_score_group_max` | `score` | 0 to 20,000 | Garmin endurance score, group maximum. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `subjective_fatigue` | `rating` | 1 to 4 | Imported provider wellness rating (1-4). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `subjective_soreness` | `rating` | 1 to 4 | Imported provider wellness rating (1-4). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `subjective_stress` | `rating` | 1 to 4 | Imported provider wellness rating (1-4). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `subjective_mood` | `rating` | 1 to 4 | Imported provider wellness rating (1-4). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `w_prime` | `J` | 0 to 200,000 | W prime (anaerobic work capacity) from the Intervals.icu sport setting. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `height` | `cm` | 30 to 300 | Body height from the Intervals.icu athlete record. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `zone2_pace` | `m/s` | 0 to 15 | Zone-2 pace from the Intervals.icu sport setting. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `indoor_ftp` | `W` | 0 to 2,500 | Indoor FTP from the Intervals.icu sport setting. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `session_load` | `load` | 0 to 10,000 | Local TSS-scale load of one session (card M6). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `intensity_factor` | `%` | 0 to 1,000 | Local intensity factor of one session (card M6). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `efficiency_factor` | `ratio` | 0 to 20 | Local efficiency factor of one session (card M8). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `variability_index` | `ratio` | 0 to 10 | Local variability index of one session (card M8). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `mechanical_work` | `kJ` | 0 to 1,000,000 | Local mechanical work of one session (card M8). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `aerobic_decoupling` | `%` | -100 to 100 | Local aerobic decoupling of one session (card M8). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `body_battery_before_sleep` | `score` | 0 to 100 | Last Body Battery level up to four hours before sleep (derived locally). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `morning_body_battery` | `score` | 0 to 100 | First Body Battery level after waking (derived locally). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `activity_weather_temperature` | `C` | -90 to 60 | Air temperature during one outdoor ride or run (Open-Meteo model, derived locally). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `activity_weather_apparent_temperature` | `C` | -120 to 80 | Apparent temperature during one outdoor ride or run; from 25 C the Coach names heat. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `activity_weather_humidity` | `%` | 0 to 100 | Relative humidity during one outdoor ride or run. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `activity_weather_wind_speed` | `m/s` | 0 to 120 | Wind speed at 10 m during one outdoor ride or run. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `activity_weather_precipitation` | `mm` | 0 to 1,000 | Precipitation that fell during one outdoor ride or run. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `activity_weather_wind_direction` | `deg` | 0 to 360 | Direction the wind came from (10 m) during one outdoor ride or run; none in calm wind. | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `activity_weather_headwind` | `m/s` | -120 to 120 | Mean wind component along the direction of travel of one outdoor ride or run on its own track; + into the wind (an estimate). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |
| `skinfold_chest` | `mm` | 2 to 80 | Chest skinfold of a 3-site Jackson-Pollock measurement (men), entered by the athlete. | `skinfolds.py` | unproduced by providers |
| `skinfold_abdomen` | `mm` | 2 to 80 | Abdomen skinfold of a 3-site Jackson-Pollock measurement (men), entered by the athlete. | `skinfolds.py` | unproduced by providers |
| `skinfold_thigh` | `mm` | 2 to 80 | Thigh skinfold of a 3-site Jackson-Pollock measurement (men and women), entered by the athlete. | `skinfolds.py` | unproduced by providers |
| `skinfold_triceps` | `mm` | 2 to 80 | Triceps skinfold of a 3-site Jackson-Pollock measurement (women), entered by the athlete. | `skinfolds.py` | unproduced by providers |
| `skinfold_suprailiac` | `mm` | 2 to 80 | Suprailiac skinfold of a 3-site Jackson-Pollock measurement (women), entered by the athlete. | `skinfolds.py` | unproduced by providers |
| `first_threshold_hr` | `bpm` | 0 to 250 | The athlete's first threshold heart rate (LT1) of one sport, valid from its day; 0 is a clear (#4522). | none | retired (#4866): not produced, no reader, v36 deleted the stored rows |

## Canonical vocabulary

Every enumeration of `backend/canonical/vocabulary.py`. Values are stored as text and must stay readable; "Named by" lists the provider mapper modules that name the member in code (blank: no mapper does; the producer is a local derivation, the athlete, or nothing). `MetricKind` is in its own section above.

### `ProviderId`

Enum where members are also (and must be) strings

| Value | Named by |
|---|---|
| `intervals` | |
| `garmin` | `garmin_activity_mapping.py`, `garmin_health_mapping.py` |
| `wahoo` | |

### `SourceKind`

Enum where members are also (and must be) strings

| Value | Named by |
|---|---|
| `provider_reported` | `garmin_activity_mapping.py`, `garmin_health_mapping.py` |
| `device_measured` | `garmin_health_mapping.py` |
| `derived` | none |
| `ai_estimate` | |
| `athlete_entered` | |
| `profile` | |

### `RecordingOrigin`

Device brand or app that recorded an activity.

| Value | Named by |
|---|---|
| `garmin` | `garmin_activity_mapping.py`, `garmin_health_mapping.py` |
| `wahoo` | `garmin_activity_mapping.py` |
| `strava` | none |
| `zwift` | `garmin_activity_mapping.py` |
| `manual` | `garmin_activity_mapping.py`, `garmin_health_mapping.py` |
| `upload` | none |
| `unknown` | |

### `DeviceType`

The device class that recorded the activity.

| Value | Named by |
|---|---|
| `watch` | none |
| `bike_computer` | |
| `chest_strap` | |
| `power_meter` | |

### `Sport`

Enum where members are also (and must be) strings

| Value | Named by |
|---|---|
| `ride` | `garmin_activity_mapping.py`, `garmin_health_mapping.py` |
| `run` | `garmin_activity_mapping.py`, `garmin_health_mapping.py` |
| `swim` | `garmin_activity_mapping.py` |
| `walk` | `garmin_activity_mapping.py` |
| `hike` | `garmin_activity_mapping.py` |
| `strength` | `garmin_activity_mapping.py` |
| `row` | `garmin_activity_mapping.py` |
| `nordic_ski` | `garmin_activity_mapping.py` |
| `alpine_ski` | `garmin_activity_mapping.py` |
| `yoga` | `garmin_activity_mapping.py` |
| `other` | `garmin_activity_mapping.py` |

### `Environment`

Enum where members are also (and must be) strings

| Value | Named by |
|---|---|
| `outdoor` | `garmin_activity_mapping.py` |
| `indoor` | `garmin_activity_mapping.py` |
| `virtual` | `garmin_activity_mapping.py` |
| `unknown` | `garmin_activity_mapping.py` |

### `ActivityPurpose`

Why an activity was done, where a source says so. RACE and COMMUTE come from the provider's event type (Garmin ``eventType.typeKey``) or, for RACE, from a stored competition on the same local date and sport. WARMUP and COOLDOWN are reserved for the athlete's own marking. An activity without any of these is ordinary training.

| Value | Named by |
|---|---|
| `training` | |
| `race` | `garmin_activity_mapping.py` |
| `commute` | `garmin_activity_mapping.py` |
| `warmup` | |
| `cooldown` | |

### `Terrain`

The surface an activity was done on, where the provider type names it. Orthogonal to ``Sport`` and ``Environment``: a trail run is a RUN, OUTDOOR, TRAIL. UNKNOWN when the type names no surface.

| Value | Named by |
|---|---|
| `road` | `garmin_activity_mapping.py` |
| `trail` | `garmin_activity_mapping.py` |
| `track` | `garmin_activity_mapping.py` |
| `gravel` | `garmin_activity_mapping.py` |
| `mountain` | `garmin_activity_mapping.py` |
| `treadmill` | `garmin_activity_mapping.py` |
| `pool` | `garmin_activity_mapping.py` |
| `open_water` | `garmin_activity_mapping.py` |
| `unknown` | `garmin_activity_mapping.py` |

### `Assist`

Motor assistance: ELECTRIC for e-bikes, NONE when the provider type names a sport without assistance, UNKNOWN when the type is not known.

| Value | Named by |
|---|---|
| `none` | `garmin_activity_mapping.py` |
| `electric` | `garmin_activity_mapping.py` |
| `unknown` | `garmin_activity_mapping.py` |

### `LoadModel`

Provider model that produced an activity's reported training load. Every member is a provider's own calculation, never a local method: a local session-RPE load is not a LoadModel (see #1427). ``UNKNOWN`` marks a load whose model the provider does not name.

| Value | Named by |
|---|---|
| `intervals_training_load` | none |
| `garmin_training_load` | `garmin_activity_mapping.py` |
| `trimp` | |
| `tss` | |
| `unknown` | `garmin_activity_mapping.py` |

### `ObservationAggregation`

How an observation's value summarizes its instant or period (optional).

| Value | Named by |
|---|---|
| `sample` | `garmin_health_mapping.py` |
| `total` | `garmin_health_mapping.py` |
| `mean` | `garmin_health_mapping.py` |
| `minimum` | `garmin_health_mapping.py` |
| `maximum` | |

### `CategoricalDomain`

Provider status vocabularies kept as codes, never as numeric measurements. Stored as text without a SQL CHECK, so a mapper can add a domain without a schema change.

| Value | Named by |
|---|---|
| `training_status` | |
| `readiness_level` | |
| `hrv_status` | |

### `SleepKind`

Enum where members are also (and must be) strings

| Value | Named by |
|---|---|
| `night` | |
| `unknown` | |

### `ZoneConfigurationMetric`

Metric of a zone configuration. Separate from ZoneMetric, whose members are CHECKed by the released activity detail tables.

| Value | Named by |
|---|---|
| `heart_rate` | none |
| `power` | none |
| `pace` | none |

### `ZonePercentBasis`

The reference value that percent zone limits are relative to.

| Value | Named by |
|---|---|
| `threshold` | none |
| `maximum` | |
| `reserve` | |

### `ProjectionState`

Lifecycle of a row projected from one source record (schema version 15). A reprojection that no longer emits a row retires it instead of deleting it.

| Value | Named by |
|---|---|
| `active` | |
| `retired` | |

### `ProviderRecordState`

Lifecycle of a raw provider record. Deleted records are kept for sync.

| Value | Named by |
|---|---|
| `active` | |
| `deleted` | |

### `ActivityRecordState`

Lifecycle of a provider activity record linked to a canonical session.

| Value | Named by |
|---|---|
| `active` | |
| `deleted` | |
| `invalid` | |

### `ActivityLinkKind`

How an activity session was linked to its primary provider activity.

| Value | Named by |
|---|---|
| `single` | |
| `exact` | |
| `heuristic` | |
| `confirmed` | |

### `ActivitySessionState`

Lifecycle of a canonical activity session.

| Value | Named by |
|---|---|
| `active` | |
| `hidden` | |
| `duplicate` | |
| `deleted` | |

### `RemoteEntityKind`

Kind of local entity that a provider-neutral remote link refers to.

| Value | Named by |
|---|---|
| `library_workout` | |
| `planned_unit` | |
| `competition` | |
| `observation` | |
| `body_composition` | |
| `nutrition_entry` | |
| `nutrition_day` | |
| `lifestyle_illness` | |
| `sleep_schedule` | |
| `garmin_wellness_day` | |

### `RemoteLinkState`

Synchronization state of one local entity at one remote provider.

| Value | Named by |
|---|---|
| `pending` | |
| `synced` | |

### `ActivityDetailKind`

| Value | Meaning | Produced by |
|---|---|---|
| `streams` | `ActivityStreamSet` | Garmin mapper, FIT mapper |
| `laps` | `ActivityLapSet` | Garmin mapper, FIT mapper |
| `heart_rate_zones` | `ZoneDistribution` with metric `heart_rate` | Garmin mapper, derived (not stored) |
| `power_zones` | `ZoneDistribution` with metric `power` | Garmin mapper, derived (not stored) |
| `strength_sets` | `ActivityStrengthSetSet` (schema version 22) | Garmin mapper, FIT mapper |

### `ActivityDetailOrigin`

| Value | Meaning | Produced by |
|---|---|---|
| `fetch` | Mapped from a provider response fetched by this build | Garmin mapper, FIT mapper, derived |
| `legacy_backfill` | Mapped from a detail document cached by an earlier release | none (only the removed Intervals.icu legacy mapper wrote it) |

### `StreamChannel`

Members `time_s`, `distance_m`, `altitude_m`, `grade_pct`, `speed_mps`, `power_w`, `heart_rate_bpm`, `cadence_rpm`, `temperature_c`, `moving`, `latitude_deg`, `longitude_deg`, `ground_contact_time_ms`, `ground_contact_balance_pct`, `vertical_oscillation_cm`, `vertical_ratio_pct`, `step_length_m`, `respiration_rate_brpm`, `performance_condition`, `stamina_137_pct`, `stamina_138_pct`; units and producers in the `ActivityStreamSet` channel table.

### `StreamResolution`

| Value | Meaning | Produced by |
|---|---|---|
| `full` | Every recorded point kept | FIT mapper |
| `downsampled` | Chart-sized series | Garmin mapper (`details` part, 2,000-point chart) |

### `HeartRateSource`

| Value | Meaning | Produced by |
|---|---|---|
| `chest_strap` | An external ANT+ heart rate device (type 120) is listed in the file | FIT mapper |
| `optical` | A Garmin file lists its devices but no external heart rate device | FIT mapper (heuristic) |
| `unknown` | Heart rate present, no device list or not a Garmin file | FIT mapper |

### `PowerSource`

| Value | Meaning | Produced by |
|---|---|---|
| `power_meter` | An external bike power device (ANT+ type 11) is listed | FIT mapper |
| `trainer` | An external fitness equipment device (type 17) is listed, no power meter | FIT mapper |
| `estimated` | A Garmin file lists its devices but no external power device (a watch's running power) | FIT mapper (heuristic) |
| `unknown` | Power present, no device list or not a Garmin file | FIT mapper |

### `SensorRole`

| Value | Meaning | Produced by |
|---|---|---|
| `heart_rate` | A heart rate strap or band | FIT mapper |
| `power_meter` | A power meter (pedals, crank, hub) | FIT mapper |
| `trainer` | A smart trainer | FIT mapper |

### `DfaQuality`

| Value | Meaning | Produced by |
|---|---|---|
| `good` | At least 20 windows, at most 3 % artifacts and a clear fit | `dfa_alpha1.first_threshold` |
| `low` | An estimate that misses one of those criteria | `dfa_alpha1.first_threshold` |

### `LapKind`

| Value | Meaning | Produced by |
|---|---|---|
| `lap` | Plain lap or interval of unknown role | Garmin mapper (always); FIT mapper (`intensity` 0 or unknown) |
| `work` | Work interval | FIT mapper (`intensity` 5, interval) |
| `recovery` | Recovery interval | FIT mapper (`intensity` 1 rest or 4 recovery) |
| `warmup` | Warm-up | FIT mapper (`intensity` 2) |
| `cooldown` | Cool-down | FIT mapper (`intensity` 3) |

### `LapSource`

| Value | Meaning | Produced by |
|---|---|---|
| `provider_intervals` | Intervals detected or labelled by the provider | none (only the removed Intervals.icu mapper set it) |
| `device_laps` | Laps recorded by the device | Garmin mapper (`lapDTOs`), FIT mapper (lap messages) |
| `splits` | Fixed-distance splits computed by the provider | No module. Only ranked in `detail_merge._LAP_SOURCE_RANK`. |

### `LapTrigger`

What ended a device lap, the FIT `lap_trigger` names (schema version 31). A newer FIT number is `None` on the lap.

| Value | Meaning | Produced by |
|---|---|---|
| `manual` | The athlete pressed the lap button | FIT mapper (`lap_trigger` 0) |
| `time` | A time interval ended | FIT mapper (`lap_trigger` 1) |
| `distance` | A distance interval ended | FIT mapper (`lap_trigger` 2) |
| `position_start` | The start position was reached | FIT mapper (`lap_trigger` 3) |
| `position_lap` | The lap position was reached | FIT mapper (`lap_trigger` 4) |
| `position_waypoint` | A waypoint was reached | FIT mapper (`lap_trigger` 5) |
| `position_marked` | A marked position was reached | FIT mapper (`lap_trigger` 6) |
| `session_end` | The session ended | FIT mapper (`lap_trigger` 7) |
| `fitness_equipment` | The fitness equipment ended the lap | FIT mapper (`lap_trigger` 8) |

### `WorkoutStepIntensity`

The intensity a device workout step names (`workout_step` field 7).

| Value | Meaning | Produced by |
|---|---|---|
| `active` | Active | FIT mapper (`workout_step` intensity 0) |
| `rest` | Rest | FIT mapper (intensity 1) |
| `warmup` | Warm-up | FIT mapper (intensity 2) |
| `cooldown` | Cool-down | FIT mapper (intensity 3) |
| `recovery` | Recovery | FIT mapper (intensity 4) |
| `interval` | Interval | FIT mapper (intensity 5) |
| `other` | Any other intensity | FIT mapper (any other or missing) |

### `WorkoutDurationType`

What ends a device workout step; any other FIT duration type is `other`, without a value (`workout_step` field 1).

| Value | Meaning | Produced by |
|---|---|---|
| `time` | A time in seconds | FIT mapper (`workout_step` duration type 0, /1000 s) |
| `distance` | A distance in metres | FIT mapper (duration type 1, /100 m) |
| `open` | No end set | FIT mapper (duration type 5) |
| `reps` | A number of repetitions | FIT mapper (duration type 29) |
| `hr_below` | Until the heart rate is below a value (bpm) | FIT mapper (duration type 2; a value above 100 is bpm plus 100) |
| `hr_above` | Until the heart rate is above a value (bpm) | FIT mapper (duration type 3; same offset) |
| `power_below` | Until the power is below a value (W) | FIT mapper (duration type 14; a value above 1000 is W plus 1000) |
| `power_above` | Until the power is above a value (W) | FIT mapper (duration type 15; same offset) |
| `repeat` | Repeat the steps from `repeat_from` `repeat_count` times | FIT mapper (duration type 6, repeat until steps complete: value is the step to return to, target value the count) |
| `other` | Any other duration type | FIT mapper (any other or missing duration type, without a value) |

### `WorkoutTargetType`

What a device workout step aims at; any other FIT target is `other` (`workout_step` field 3).

| Value | Meaning | Produced by |
|---|---|---|
| `speed` | A speed | FIT mapper (`workout_step` target type 0) |
| `heart_rate` | A heart rate | FIT mapper (target type 1) |
| `power` | A power | FIT mapper (target type 4) |
| `cadence` | A cadence | FIT mapper (target type 3) |
| `open` | No target | FIT mapper (target type 2; also every repeat step) |
| `other` | Any other target | FIT mapper (any other or missing target type) |

### `WorkoutTargetUnit`

The unit of a device workout step's target range (`workout_step` fields 5 and 6; both bounds in one unit, else no range).

| Value | Meaning | Produced by |
|---|---|---|
| `mps` | Metres per second | FIT mapper (speed range, /1000) |
| `bpm` | Beats per minute | FIT mapper (heart rate range above 100, minus 100) |
| `pct_max_hr` | Percent of the maximum heart rate | FIT mapper (heart rate range up to 100) |
| `w` | Watts | FIT mapper (power range above 1000, minus 1000) |
| `pct_ftp` | Percent of the functional threshold power | FIT mapper (power range up to 1000) |
| `rpm` | Revolutions per minute | FIT mapper (cadence range) |

### `DeviceHeartRateCalc`

How the watch derives its heart rate zones (FIT `hr_calc_type`, `zones_target` field 5).

| Value | Meaning | Produced by |
|---|---|---|
| `custom` | Zones the athlete set | FIT mapper (`zones_target` hr calc type 0) |
| `percent_max_hr` | Percent of the maximum heart rate | FIT mapper (hr calc type 1) |
| `percent_hrr` | Percent of the heart rate reserve | FIT mapper (hr calc type 2) |
| `percent_lthr` | Percent of the lactate threshold heart rate | FIT mapper (hr calc type 3) |

### `DevicePowerCalc`

How the watch derives its power zones (FIT `pwr_calc_type`, `zones_target` field 7).

| Value | Meaning | Produced by |
|---|---|---|
| `custom` | Zones the athlete set | FIT mapper (`zones_target` power calc type 0) |
| `percent_ftp` | Percent of the functional threshold power | FIT mapper (power calc type 1) |

### `ZoneMetric`

| Value | Meaning | Produced by |
|---|---|---|
| `heart_rate` | Time in heart-rate zones (bpm) | Garmin mapper (`hr_zones`), derived |
| `power` | Time in power zones (W) | Garmin mapper (`power_zones`), derived |

### `StrengthSetType`

| Value | Meaning | Produced by |
|---|---|---|
| `active` | An executed set | Garmin mapper (`setType` `ACTIVE`), FIT mapper (`set_type` 1) |
| `rest` | The rest after a set | Garmin mapper (`setType` `REST`), FIT mapper (`set_type` 0) |

### `StrengthSetSource`

| Value | Meaning | Produced by |
|---|---|---|
| `garmin_exercise_sets` | Garmin exercise sets, including the athlete's corrections in Connect | Garmin mapper |
| `fit_set_messages` | FIT `set` messages (225) of the original activity file | FIT mapper (Garmin or Wahoo provenance) |

### `ExerciseCategory`

The FIT `exercise_category` enum 0 to 32. The FIT mapper takes the number (field 7 of the set message) and indexes `_FIT_EXERCISE_CATEGORIES`; the Garmin mapper takes the upper-case `category` code of the most probable exercise and applies `ExerciseCategory(code.lower())`. Garmin code and FIT name are the same text in different case.

| FIT number | Garmin code | Value |
|---|---|---|
| 0 | `BENCH_PRESS` | `bench_press` |
| 1 | `CALF_RAISE` | `calf_raise` |
| 2 | `CARDIO` | `cardio` |
| 3 | `CARRY` | `carry` |
| 4 | `CHOP` | `chop` |
| 5 | `CORE` | `core` |
| 6 | `CRUNCH` | `crunch` |
| 7 | `CURL` | `curl` |
| 8 | `DEADLIFT` | `deadlift` |
| 9 | `FLYE` | `flye` |
| 10 | `HIP_RAISE` | `hip_raise` |
| 11 | `HIP_STABILITY` | `hip_stability` |
| 12 | `HIP_SWING` | `hip_swing` |
| 13 | `HYPEREXTENSION` | `hyperextension` |
| 14 | `LATERAL_RAISE` | `lateral_raise` |
| 15 | `LEG_CURL` | `leg_curl` |
| 16 | `LEG_RAISE` | `leg_raise` |
| 17 | `LUNGE` | `lunge` |
| 18 | `OLYMPIC_LIFT` | `olympic_lift` |
| 19 | `PLANK` | `plank` |
| 20 | `PLYO` | `plyo` |
| 21 | `PULL_UP` | `pull_up` |
| 22 | `PUSH_UP` | `push_up` |
| 23 | `ROW` | `row` |
| 24 | `SHOULDER_PRESS` | `shoulder_press` |
| 25 | `SHOULDER_STABILITY` | `shoulder_stability` |
| 26 | `SHRUG` | `shrug` |
| 27 | `SIT_UP` | `sit_up` |
| 28 | `SQUAT` | `squat` |
| 29 | `TOTAL_BODY` | `total_body` |
| 30 | `TRICEPS_EXTENSION` | `triceps_extension` |
| 31 | `WARM_UP` | `warm_up` |
| 32 | `RUN` | `run` |
| 33 and above | any other valid code | `other` |

Rules outside the table:

- FIT: the category field is an array; the first entry that is an integer and not 65534 (unknown) decides. An invalid entry (65535) decodes to `None` and is skipped. A number above 32 gives `other`. No usable entry gives `None`.
- Garmin: a `category` that is not an upper-case identifier `[A-Z0-9_]{1,64}` gives `None` (the exercise `name` is still read). A valid code that is not a value above gives `other`, and the code becomes `exercise_name` when the exercise has no usable `name`. The literal code `OTHER` gives `other` and keeps `name`.
- The FIT mapper never sets `exercise_name`; the Garmin mapper sets it from the exercise `name` when it is an upper-case code.

Consumers (): `other`, `cardio`, `warm_up`, `run` are neutral for the leg rule; `squat`, `deadlift`, `lunge`, `leg_curl`, `calf_raise`, `hip_raise`, `hip_swing`, `olympic_lift`, `plyo`, `total_body` count as leg categories.

### `ZoneBoundarySource`

| Value | Meaning | Produced by |
|---|---|---|
| `provider_reported` | Bounds taken from the provider response | Garmin mapper (every zone has `zoneLowBoundary` and they rise with the zone number) |
| `profile` | Bounds from the athlete's zone settings | derived () |
| `unknown` | No usable bounds | Garmin mapper (otherwise) |

## Canonical record `ActivityRecord`

Defined in `backend/canonical/records.py`. One provider's record of a completed activity; frozen dataclass, validated in `__post_init__` (a value outside its bounds raises, so mappers bound-check first and turn a bad value into `None` plus a `MappingIssue`). Only one mapper constructs it from provider data: `garmin_activity_mapping.py`; its records feed the `garmin_activities` rows. The provenance block (`provenance.provider`, `provenance.source_kind`, `provenance.source_record_id`, `provenance.recorded_by`, `provenance.retrieved_at`, `provenance.label`) is described per module below; its record classes are documented elsewhere.

Evidence column abbreviations: G = `garmin_activity_mapping.py`, W = . "-" = the module never sets the field (it keeps the dataclass default `None`, or `unknown` for `terrain`/`assist`).

Shared rule `activity_duration_s(sport, moving, timer, elapsed)`: `active = moving or (timer if timer is not None else elapsed)`; for `Sport.STRENGTH` with a non-zero `elapsed` the result is `max(active or 0, elapsed)`. A zero `moving` falls through to `timer`/`elapsed`; a zero `timer` or `elapsed` is kept as a measured zero.

| Field | Type and unit | G | W | Notes |
|---|---|---|---|---|
| `activity_id` | text, provider activity id | yes | yes | Not unique across providers; a session id is separate (see "Activity summary resolution"). |
| `provenance` | `Provenance` | yes | yes | `provider` = `garmin` / `wahoo`; `source_kind` = `provider_reported` for both; `source_record_id` = the activity id; `retrieved_at` = the fetch time passed to the mapper. |
| `sport` | `Sport` | yes | yes | Type tables per module. |
| `environment` | `Environment` | yes | yes | `unknown` unless the type or (Garmin) the identity text names it. |
| `started_at` | aware datetime | yes | yes | Instant; offset kept as sent. |
| `duration_s` | s, 0..604800 | yes | yes | `activity_duration_s`; moving time first. |
| `distance_m` | m, 0..2,000,000 | yes | yes | |
| `load` | provider load, 0..10,000 | yes | yes | Scale given by `load_model`. |
| `load_model` | `LoadModel` | yes | yes | G `garmin_training_load`, W `tss`; `unknown` without a load. `trimp` is not emitted. |
| `avg_hr` | bpm, 20..250 | yes | yes | |
| `avg_power` | W, 0..5000 | yes | yes | |
| `name` | text, max 200 | yes | yes | |
| `moving_duration_s` | s | yes | yes | Provider's own moving time. |
| `elevation_gain_m` | m, 0..100,000 | yes | yes | |
| `normalized_power` | W | yes | yes | W: zero becomes `None`. |
| `avg_cadence` | rpm, 0..300, one leg for runs | yes | yes | G halves run steps/min. |
| `energy_kj` | kJ, 0..1,000,000 | - | yes | W only (`work_accum` J / 1000). |
| `elapsed_duration_s` | s | yes | yes | Including pauses. |
| `max_hr` | bpm | yes | - | |
| `max_speed_mps` | m/s, 0..100 | yes | - | |
| `max_power_w` | W | yes | - | |
| `min_hr` | bpm | yes | - | G from the merged `activity_ratings` row. |
| `elevation_high_m` | m, -500..9000 | yes | - | `elevation_low_m` must not exceed it. |
| `elevation_low_m` | m, -500..9000 | yes | - | |
| `steps` | count, 0..1,000,000 | yes | - | |
| `device_type` | `DeviceType` | yes | yes | Only `bike_computer` (G/W via `wahoo_device_type`). `chest_strap` and `power_meter` are never emitted. |
| `intensity` | % of FTP, 0..1000 | - | - | Provider intensity factor. |
| `rpe` | 0..10 | yes | - | G: raw 10..100 divided by 10 (1..10). |
| `feel` | 0..10 | yes | - | Both on the 1 (strong) .. 5 (weak) scale; G converts from 0..100. |
| `avg_speed_mps` | m/s | yes | - | |
| `weighted_avg_speed_mps` | m/s | - | - | |
| `grade_adjusted_speed_mps` | m/s | yes | - | |
| `pace_mps` | m/s | - | - | |
| `ftp_w` | W | - | - | |
| `eftp_w` | W | - | - | |
| `vo2max` | 0..100 | yes | - | |
| `avg_temp_c` | deg C, -60..70 | - | - | |
| `min_temp_c` | deg C | yes | - | |
| `max_temp_c` | deg C | yes | - | |
| `elevation_loss_m` | m | yes | - | |
| `lap_count` | count, 0..10,000 | yes | - | |
| `aerobic_training_effect` | 0.0..5.0 | yes | - | |
| `anaerobic_training_effect` | 0.0..5.0 | yes | - | |
| `water_estimated_ml` | ml, 0..50,000 | yes | - | |
| `energy_kcal` | kcal, 0..20,000 | yes | yes | Zero becomes `None` in G and W. |
| `ground_contact_time_ms` | ms, 0..2,000 | yes | - | Running dynamics (#1870), only with a supporting sensor; zero is not measured and becomes `None`. |
| `ground_contact_balance_pct` | percent of the contact time on the left foot, 0..100 | yes | - | Same. |
| `vertical_oscillation_cm` | cm, 0..30 | yes | - | Same. |
| `vertical_ratio_pct` | percent, 0..30 | yes | - | Same. |
| `step_length_m` | m, 0..4 | yes | - | Garmin sends centimetres as `avgStrideLength`; divided by 100. Same zero rule. |
| `power_zone_times_s` | tuple of (`Z<n>`, s), max 20 | yes | - | |
| `hr_zone_times_s` | tuple of (`Z<n>`, s), max 20 | yes | - | |
| `pace_zone_times_s` | tuple of (`Z<n>`, s), max 20 | - | - | |
| `planned_event_id` | text, max 200 | - | - | Provider calendar event the activity was paired with. |
| `device_name` | text, max 200 | - | - | |
| `training_effect_label` | upper-case text, max 50 | yes | - | |
| `external_ref` | `ExternalRef` (`upstream`, `upstream_id`) | - | - | Upstream Garmin or Wahoo activity id of a synchronized copy. |
| `local_offset_minutes` | min, quarter-hour offset within 14 h | yes | yes | Dates the activity on the day it was lived. |
| `terrain` | `Terrain` | yes | yes | |
| `assist` | `Assist` | yes | yes | |
| `native_type` | text, max 64 | yes | yes | Provider type key / id / name as sent. |
| `purpose` | `ActivityPurpose` or `None` | yes | - | G only, from `eventType`. |

Helpers on the record module: `session_terrain(records)` returns the first non-`unknown` terrain in the given (primary first) order; `session_assist(records)` returns `electric` if any record says so, else the first non-`unknown` value.

### Canonical fields not produced by this scope

Fields set by neither the Garmin nor the Wahoo mapper (only the removed Intervals.icu mapper set them, so no provider produces them any more): `intensity`, `weighted_avg_speed_mps`, `pace_mps`, `ftp_w`, `eftp_w`, `avg_temp_c`, `pace_zone_times_s`, `planned_event_id`, `device_name`, `external_ref`. Their values exist only on Intervals.icu records of an older database. Enum members never emitted by these mappers: `ActivityPurpose` `training`, `warmup`, `cooldown`; `LoadModel` `trimp`; `DeviceType` `chest_strap`, `power_meter`; `RecordingOrigin` `strava` and `upload` (only the removed Intervals.icu mapper set them).

### `garmin_activity_mapping.py`

Status: Live. Called for every Garmin activity sync through `garmin_ingest_plan` (`canonical_plans.py`, via `_garmin_activity_mapper`), for replay of stored rows through `reprojection_plan`, and by `project_garmin_snapshot`.
Mapper version: **21**
Inputs: Garmin activity list rows (`get_activities_by_date`, SDK and Personal API share the key names), merged by `merge_training_load_rows` with the dedicated per-activity rows `training_load_activities` and `activity_ratings` (single-activity `summaryDTO`). Entry point `map_garmin_activities(rows, zone, retrieved_at)`.
Evidence: observed in `garmin_activity_list_entry_run_2026-11-03` (SDK) and `garmin_personal_activity_list_2026-11-03` (Personal API) for all keys not named under "documented" below; `directWorkoutRpe`, `directWorkoutFeel`, `minHR` observed under `summaryDTO` in `garmin_activity_detail_run_2026-11-03` and `garmin_personal_activity_detail_run_2026-11-03`. Documented only (code, no payload): `movingTime`, `averagePower`, `maxHeartRate`, `trainingEffect`, `averageBikingCadenceInRevPerMinute` (the sample is a run), `id` (alias of `activityId` in `merge_training_load_rows`), and zones above 5 (`hrTimeInZone_6`..`_20`, `powerTimeInZone_6`..`_20`). All sample values observed are from a run; ride and strength shapes are unverified against a payload.

General rules: first alias that carries a value wins (`_present`: not `None`, not blank text); a present but invalid value gives a `MappingIssue` and `None`, no fallback to a later alias (exception: start time). Numbers go through `coerce_number` (finite number or dot-decimal text) and a bounds check.

| Canonical field | Provider key(s) | Unit / conversion | Notes |
|---|---|---|---|
| `activity_id` | `activityId` | int or text, 1..64 chars `[A-Za-z0-9][A-Za-z0-9_-]*`, stringified | `_activity_id`. Required; booleans rejected. A row without it is dropped. |
| `provenance` | - | `provenance.provider` = `garmin`; `provenance.source_kind` = `provider_reported`; `provenance.source_record_id` = `activity_id`; `provenance.retrieved_at` = argument; `provenance.label` = `GARMIN_LABEL` ("Garmin Connect") | `_provenance`. `Provenance` arguments set: `provider`, `source_kind`, `source_record_id`, `recorded_by`, `retrieved_at`, `label`. |
| `provenance.recorded_by` | `manualActivity`, `manufacturer` | `manualActivity` exactly `True` -> `manual`; else `manufacturer` upper-cased, text starting `WAHOO` -> `wahoo`, `ZWIFT` -> `zwift`; anything else -> `garmin` | `_recorded_by`. A Wahoo or Zwift recording relayed through Garmin Connect is therefore not a Garmin recording. Observed: `manualActivity`, `manufacturer` in both list payloads. |
| `started_at` | `startTimeGMT` -> `startTimeLocal` | ISO text; naive GMT read as UTC; naive local read as wall time in the athlete zone (`localize_wall_time`: ambiguous time -> first occurrence, spring gap -> forward); aware text keeps its offset | `_start_time`. An invalid GMT is reported and local is tried; both absent -> `MISSING`, row dropped. A value not representable in the athlete zone is rejected. Observed: both keys, naive 19-character text. |
| `local_offset_minutes` | `startTimeGMT`, `startTimeLocal` | `startTimeLocal` minus `startTimeGMT` (wall-clock difference), rounded to 15 min, within +-14 h (`wall_clock_offset_minutes`) | `_local_offset`. Only when `started_at` came from `startTimeGMT`; if local was the fallback, `None`. `timeZoneId` (observed in the SDK entry only) is not read. |
| `sport`, `environment` | `activityType.typeKey` (dict) or `activityType` (plain text) | key stripped, case-folded, cut to 200 chars; table `GARMIN_ACTIVITY_TYPES`; unknown key -> text classifiers on `typeKey` + space + `activityName` | `_type_key`, `_sport_and_environment`. Where the table gives `unknown`, `classify_environment_text` of the same identity text may set `virtual` (terms `virtual`, `zwift`) or `indoor` (`indoor`, `trainer`, `treadmill`, `laufband`). `outdoor` is set only by the table. Observed: `activityType.typeKey`. |
| `terrain`, `assist` | same key | `GARMIN_ACTIVITY_QUALIFIERS`; a key in the type table without an entry -> `unknown`, `none`; a key outside the table -> `unknown`, `unknown` | `_qualifiers`. |
| `native_type` | same key | the cleaned key cut to 64 chars | `None` without a key. |
| `duration_s` | `movingDuration`; `duration` -> `movingTime`; `elapsedDuration` -> `duration` | `activity_duration_s(sport, moving=movingDuration, timer=duration->movingTime, elapsed=elapsedDuration->duration)`, s | Strength: the longer elapsed time wins (`duration` is only the active timer time). Observed: `movingDuration`, `duration`, `elapsedDuration`; `movingTime` documented. |
| `moving_duration_s` | `movingDuration` | s, 0..604800 | No `movingTime` fallback (that key is a timer-time alias). |
| `elapsed_duration_s` | `elapsedDuration` -> `duration` | s | `movingTime` is not elapsed time and is excluded. |
| `distance_m` | `distance` | m, 0..2,000,000 | |
| `load` | `activityTrainingLoad` | Garmin training load, 0..10,000 | Overridden by a `training_load_activities` row of the same activity. Zero stays zero. |
| `load_model` | `activityTrainingLoad` | `garmin_training_load` if `load` is not `None`, else `unknown` | |
| `training_effect_label` | `trainingEffectLabel` | stripped, upper-cased, cut to 50 chars | Non-text -> `INVALID_TYPE`. Observed. |
| `avg_hr` | `averageHR` | bpm, 20..250 | |
| `max_hr` | `maxHR` -> `maxHeartRate` | bpm | |
| `min_hr` | `minHR` | bpm | From the `activity_ratings` row (observed in the detail `summaryDTO`, absent from the list rows). |
| `rpe` | `directWorkoutRpe` | raw 10..100, divided by 10 -> 1..10 | Watch RPE; the list rows carry it only through the merged rating row. |
| `feel` | `directWorkoutFeel` | raw 0 (very weak) .. 100 (very strong) -> `garmin_feel`: `5 - value / 25`, i.e. 100 -> 1 (strong), 0 -> 5 (weak) | Same conversion Intervals.icu applies on import. |
| `max_speed_mps` | `maxSpeed` | m/s | |
| `max_power_w` | `maxPower` | W | |
| `steps` | `steps` | count | |
| `avg_power` | `avgPower` -> `averagePower` | W | |
| `avg_speed_mps` | `averageSpeed` | m/s | |
| `grade_adjusted_speed_mps` | `avgGradeAdjustedSpeed` | m/s | Pace input of the local session load. |
| `elevation_gain_m` | `elevationGain` | m | |
| `normalized_power` | `normPower` | W | |
| `vo2max` | `vO2MaxValue` | 0..100 | Observed in the SDK entry only. |
| `aerobic_training_effect` | `aerobicTrainingEffect` -> `trainingEffect` | 0.0..5.0 | `trainingEffect` documented only. |
| `anaerobic_training_effect` | `anaerobicTrainingEffect` | 0.0..5.0 | |
| `elevation_high_m`, `elevation_low_m` | `maxElevation`, `minElevation` | m, -500..9000 | `_ordered_pair`: a minimum above its maximum drops both with one issue on `minElevation`. |
| `elevation_loss_m` | `elevationLoss` | m | |
| `min_temp_c`, `max_temp_c` | `minTemperature`, `maxTemperature` | deg C, -60..70 | Same pair rule. |
| `water_estimated_ml` | `waterEstimated` | ml, Garmin's sweat-loss estimate | Read by the fuelling advice of long planned units (#2804). |
| `lap_count` | `lapCount` | count | |
| `ground_contact_time_ms` | `avgGroundContactTime` | ms (observed 264.5) | Running dynamics; `_running_dynamics`. Garmin writes 0 for a value it did not measure (observed: `avgVerticalOscillation` 0 beside a vertical ratio of 8.04), so 0 is no value and no issue. Absence is normal. |
| `ground_contact_balance_pct` | `avgGroundContactBalance` -> `avgGroundContactBalanceLeft` | percent on the left foot, 0..100 (observed 49.63) | Top-level key observed; the `Left` spelling is the lap and `summaryDTO` name. |
| `vertical_oscillation_cm` | `avgVerticalOscillation` | cm, 0..30 | |
| `vertical_ratio_pct` | `avgVerticalRatio` | percent, 0..30 (observed 8.04) | |
| `step_length_m` | `avgStrideLength` | centimetres divided by 100 -> m, 0..4 (observed 116.36 cm; the laps carry the same value as `avgStepLength` 1.1636 m) | Garmin calls the distance of one step "stride length". |
| `energy_kcal` | `calories` | kcal, whole-session estimate including the resting share; `calories or None` | Zero means not estimated. |
| `avg_cadence` | `averageBikingCadenceInRevPerMinute` else `averageRunningCadenceInStepsPerMinute` | bike: rpm as sent (used when truthy); run: steps/min divided by 2 (one leg) | `_cadence`. A bike value of 0 with no run key is no cadence (`None`), as for the other providers. Run key observed; bike key documented. |
| `hr_zone_times_s`, `power_zone_times_s` | `hrTimeInZone_1`..`_20`, `powerTimeInZone_1`..`_20` | s per zone, id `Z<n>` (`n` = key number); Garmin's own zone boundaries | `_zone_times`. Absent zones are skipped; one invalid zone drops the whole distribution with one issue. `_1`..`_5` observed. |
| `purpose` | `eventType.typeKey` (dict) or `eventType` (text) | stripped, case-folded: `race` -> `race`, `transportation` -> `commute`; everything else `None` | `_purpose`; non-text key -> `INVALID_TYPE`. Observed: `eventType.typeKey` (value was a plain category, so `None`). `training`, `warmup`, `cooldown` are never emitted. |
| `device_type` | - | `_wahoo_device_type(sport, environment)` only when `provenance.recorded_by` is `wahoo` (a Wahoo ride relayed through Garmin), else `None` | The value is `bike_computer` for an outdoor or unknown-environment ride; Garmin devices get no device type. |
| `name` | `activityName` | stripped, cut to 200 chars | Non-text -> `INVALID_TYPE`. |

#### Type tables

`GARMIN_ACTIVITY_TYPES` (`typeKey` -> sport, environment):

| `typeKey` | Sport | Environment |
|---|---|---|
| `cycling`, `bmx`, `e_bike_fitness`, `e_bike_mountain`, `gravel_cycling`, `mountain_biking`, `road_biking`, `track_cycling` | `ride` | `unknown` |
| `cyclocross` | `ride` | `outdoor` |
| `indoor_cycling` | `ride` | `indoor` |
| `virtual_ride` | `ride` | `virtual` |
| `running`, `street_running`, `track_running` | `run` | `unknown` |
| `trail_running`, `obstacle_run` | `run` | `outdoor` |
| `treadmill_running`, `indoor_running` | `run` | `indoor` |
| `virtual_run` | `run` | `virtual` |
| `lap_swimming` | `swim` | `unknown` |
| `open_water_swimming` | `swim` | `outdoor` |
| `walking` | `walk` | `unknown` |
| `indoor_walking`, `treadmill_walking` | `walk` | `indoor` |
| `hiking` | `hike` | `unknown` |
| `strength_training` | `strength` | `unknown` |
| `rowing` | `row` | `unknown` |
| `indoor_rowing` | `row` | `indoor` |
| `cross_country_skiing_ws`, `skate_skiing_ws` | `nordic_ski` | `unknown` |
| `resort_skiing_snowboarding_ws` | `alpine_ski` | `unknown` |
| `backcountry_skiing_snowboarding_ws`, `backcountry_skiing` | `alpine_ski` | `outdoor` |
| `yoga` | `yoga` | `unknown` |
| `pilates`, `hiit` | `other` | `unknown` |
| `indoor_cardio` | `other` | `indoor` |

Keys outside the table use `classify_sport_text` over the identity text; its ordered terms (substring, case-insensitive): `ride bike cycling rad velo bicycle` -> `ride`; `run lauf jog` -> `run`; `swim schwimm` -> `swim`; `strength kraft weight gym` -> `strength`; `walk geh` -> `walk`; `hike wander` -> `hike`; `row ruder` -> `row`; `nordic langlauf cross_country` -> `nordic_ski`; `alpine resort_ski` -> `alpine_ski`; `yoga` -> `yoga`; nothing -> `other`. Known false positives of substring matching (for example "stride" as ride) are inherited.

`GARMIN_ACTIVITY_QUALIFIERS` (`typeKey` -> terrain, assist):

| `typeKey` | Terrain | Assist |
|---|---|---|
| `road_biking`, `street_running` | `road` | `none` |
| `gravel_cycling` | `gravel` | `none` |
| `mountain_biking` | `mountain` | `none` |
| `track_cycling`, `track_running` | `track` | `none` |
| `e_bike_fitness` | `unknown` | `electric` |
| `e_bike_mountain` | `mountain` | `electric` |
| `trail_running`, `obstacle_run` | `trail` | `none` |
| `treadmill_running`, `treadmill_walking` | `treadmill` | `none` |
| `lap_swimming` | `pool` | `none` |
| `open_water_swimming` | `open_water` | `none` |

#### Dedicated rows merged before mapping (`merge_training_load_rows`)

| Section | Keys carried | Origin |
|---|---|---|
| `training_load_activities` | `activityTrainingLoad`, `trainingEffectLabel`, `aerobicTrainingEffect` / `trainingEffect`, `anaerobicTrainingEffect` | Garmin `get_training_load_activities`; documented (no payload). |
| `activity_ratings` | `directWorkoutRpe`, `directWorkoutFeel`, `minHR` | `rating_row` in `garmin.py` copies them from the single-activity `summaryDTO`; observed in the detail payloads. Re-read for activities of the last 3 days, once for unrated ones of the last 14 days, at most 30 reads per sync (`ACTIVITY_RATING_RECHECK_DAYS`, `ACTIVITY_RATING_NEW_DAYS`, `MAX_ACTIVITY_RATING_READS`). Manual activities (`manualActivity` true) are never read; reads run newest first and the first failed read ends that sync's reads. |

Rows are matched on `activityId` (else `id`). Rows of one id combine in order, `activity_ratings` first then `training_load_activities` (`DEDICATED_ACTIVITY_SECTIONS`), a later value replacing an earlier one including an explicit null. For each alias group (`_TRAINING_LOAD_FIELDS`) in which the combined row carries a non-null value, the activity row's own aliases of that group are dropped and replaced by the carried ones; a group the combined row leaves null keeps the activity row's own value. In the ingest, stored dedicated rows come first and the payload's own rows win (`_garmin_activity_mapper`).

Not mapped (present in the list payloads, ignored): `activityUUID`, the training-effect message texts (`aerobicTrainingEffectMessage`, `anaerobicTrainingEffectMessage`), `avgElevation`, `avgRespirationRate`, `minRespirationRate`, `maxRespirationRate`, `maxDoubleCadence`, `maxRunningCadenceInStepsPerMinute`, `maxVerticalSpeed`, `bmrCalories`, `autoCalcCalories`, `differenceBodyBattery`, `moderateIntensityMinutes`, `vigorousIntensityMinutes`, `beginTimestamp`, `endTimeGMT`, `timeZoneId`, `deviceId`, `sportTypeId`, `workoutId`, `splitSummaries`, `fastestSplit_*`, `minActivityLapDuration`, locations and coordinates, owner and privacy fields, flags (`favorite`, `pr`, `parent`, `hasSplits` ...). Reason: no canonical `ActivityRecord` field for them; detail-level data (splits, laps, streams) comes from the activity-detail mappers. `isManualActivity` duplicates `manualActivity`, which is the key read. Canonical fields this module never sets: `energy_kj`, `intensity`, `weighted_avg_speed_mps`, `pace_mps`, `ftp_w`, `eftp_w`, `avg_temp_c`, `pace_zone_times_s`, `planned_event_id`, `device_name`, `external_ref`.

### `garmin_fields.py`

Status: Live, but not used by the activity mapper. `garmin_activity_mapping.py` does not import it; it holds shared Garmin health aliases (`first_present`, `GARMIN_DATE_ALIASES`, sleep, HRV, weight, FTP, readiness aliases) used by the health, weight and performance mappers (`garmin_health_mapping.py`, `garmin_weight_walk.py`, `garmin_performance_fields.py`). The one overlap with activities is the key `calories` inside `GARMIN_TOTAL_KCAL_ALIASES`, which belongs to the daily summary, not to the activity row.
Mapper version: none.
Inputs: Garmin daily and wellness payloads.
Evidence: documented only for this scope (it contributes no activity field).

| Canonical field | Provider key(s) | Unit / conversion | Notes |
|---|---|---|---|
| none for `ActivityRecord` | - | - | The activity aliases live in `garmin_activity_mapping.py`. |

Not mapped: all activity keys; see `garmin_activity_mapping.py`.

## Garmin health, wellness and sleep mappers

Conventions used in the tables of this part:

- "Src" is `Provenance.source_kind` (`device_measured` or `provider_reported`), "agg" is `Observation.aggregation`
 (`ObservationAggregation`), "window" is `MeasurementContext.window`. A field without agg/window has none.
- Evidence: **observed** names a sanitized payload file stem in `userdata/attachments/payloads/`; **documented** means
 only code, SDK or Personal API docs; "fixture `x`" names `tests/fixtures/providers/garmin/<stem>.json`, the stem that
 exercises the family in `tests/test_garmin_health_mapping.py`.
- Key lists are alias priority order: `a` → `b` means first non-empty `a`, else `b` (`_named_value`, "non-empty"
 = not `None` and not `""`; `0` counts as present).

### `garmin_health_mapping.py`

Status: Live. Since #4866 the collector stores only the sections `weight` (and its aliases `weigh_ins`, `weighIns`) and `daily_stats`, and the mapper maps nothing else; every other section is ignored without an issue. Schema v36 deleted the stored rows and observations of the retired families (sleep, HRV, heart rate, readiness, Body Battery, thresholds, load, race predictions, records and the rest). `map_garmin_health` is called per stored element by `canonical_plans.py` (ingest and re-projection,
one-element list per list section, the record itself for single-record sections) and by `snapshot_projection.py`.
Mapper version: **31** (`MAPPER_VERSION`; 31 maps the hand-logged stress levels, #4801; 30 maps the day summary's hydration, intensity-minute and whole-day pulse-ox blocks, #4798; 26 maps the day summary's wellness end, #3530; 27 maps weights only from the weigh-in lists, #3718; 29 maps a weigh-in's body composition, #4799; the other versions belong to the retired families).
Inputs: the Garmin snapshot as a mapping section name → record or list of records (`GARMIN_HEALTH_SECTION_NAMES`: `weight`, `daily_stats`);
`zone` = athlete zone (`ZoneInfo`), `retrieved_at` = fetch time of that section (`garmin_section_retrieved_at`: the
section's own freshness time, else the payload sync time).
Evidence: observed `garmin_personal_dailysummaries`, `garmin_personal_weight_range`.

#### Common construction of every observation (`_HealthMapping.emit`)

| Canonical field | Provider key(s) | Unit / conversion | Notes |
|---|---|---|---|
| `kind` | from the table of the family | none | `MetricKind` member. |
| `value` | the family's key | `MetricValue(number, kind.unit)`; the unit is the `MetricKind` unit, never read from Garmin | Number must pass `coerce_number` (finite number or dot-decimal text, no bool, no comma) except weight/body fat (`coerce_comma_decimal_number`). |
| `observed_on` | per family (see Time handling) | none | Provider day, not a UTC date, except weight epoch dates. |
| `observed_at` | none for grouped fields; weight: first present of `timestampGMT` → `timestamp` → `measurementDate` → `date` | weight: epoch > 1e11 is ms, text without offset is UTC, date-only text gives none; stored as aware UTC | Only weight, body fat and the body composition values carry it (`_observed_at`). |
| `provenance` | none | `Provenance(provider=garmin, source_kind=..., source_record_id=..., recorded_by=garmin, retrieved_at=retrieved_at, label="Garmin Connect", context=...)` | Provenance keyword fields: `provider` (`garmin`), `source_kind`, `source_record_id`, `recorded_by` (`garmin`), `retrieved_at`, `label`, `context`. `recorded_by` is `manual` for a manual weigh-in only (`sourceType` = `MANUAL`, case-insensitive). `context` is `UNKNOWN_CONTEXT` except `window` = `daytime` for the whole-day pulse-ox values. Garmin reports no device/firmware/sensor, so `device_model`, `firmware`, `sensor` stay unset. |
| `sport` | none | none | No sport is set. |
| `method` | none | none | No field has a method. |
| `aggregation` | per family | none | `mean`, `minimum` only. |
| `source_record_id` | none | `<section>:<day>` + `:<index>` when the section payload is a list (index = list position; the canonical plan stores list elements one by one, so `0`) + `:<suffix>` | Suffix is the group key (`generic`) for `daily_stats`. Weight: `weight:<day>:<n>` with `<n>` = list index of the enclosing list item, else the walk ordinal. Body fat: `body_fat:<day>:<n>` with `<n>` always the walk ordinal (pre-order mapping count), never the list index. Body composition (#4799): `<kind>:<day>:<n>` with the weight's `<n>`. |

Plausibility (`_within_bounds`, `METRIC_BOUNDS`): a value outside the closed bounds is dropped and reported as
`OUT_OF_RANGE` (issue names record index and field only). Zero is rejected for every kind except `_ZERO_ALLOWED`:
`steps`, `floors`, `daily_energy_active` and `stress`. `_UNSET_WHEN_ZERO` kinds (the daily summary's hydration,
intensity-minute and daytime SpO2 kinds, #4798) skip a `0`
silently ("not measured", no issue).

Time handling: `_record_day` takes the first present of the section's date keys: `daily_stats` uses `calendarDate` → `summaryDate` → `date`
(`GARMIN_DATE_ALIASES`). Day text must be strict `YYYY-MM-DD` (`_parse_day`). The day is
Garmin's own calendar day, never converted by the athlete zone. An undated record is reported `MISSING` (field = first date key) and not mapped.
Weight epoch milliseconds are read as a UTC date (`_epoch_day`).

Section emission order (`_SECTION_ORDER`, exported as `GARMIN_HEALTH_SECTION_NAMES`; `map_sections` and the canonical plan visit sections in it): `weight` (weight and body fat), then `daily_stats`. Ingest keeps the first value of a natural key; the order is part of the mapping. Across records the store applies one rule (`canonical_plans.GARMIN_SECTION_RANKS`, `canonical_store.upsert_observation`), in the live ingest and the re-projection alike: the later retrieval wins, then the earlier section (#2782).

#### Section index (collector call → section → mapper entry)

| Section | Garmin call (transport) | Mapper entry | Evidence |
|---|---|---|---|
| `weight` / `weigh_ins` / `weighIns` | `get_weigh_ins(start, end)` (Personal `/weight-service/weight/range/{s}/{e}?includeAll=true`) | `_map_weight`, `_WeightWalk` | observed `garmin_personal_weight_range` |
| `daily_stats` | `get_daily_summaries(start, end)` (Personal `/usersummary-service/v2/dailysummaries`), per-day `get_user_summary(day)` fallback and `_with_resting_energy` | `_GROUPED_SECTIONS["daily_stats"]` after `flatten_daily_summary` | observed `garmin_personal_dailysummaries` |

#### Wire fixtures and their shape source (#2391)

Each file under `tests/fixtures/providers/garmin/` was checked against the strongest shape evidence in the
repository; no provider account was read. Values are synthetic. All follow a recorded or observed shape:
`daily_stats` (nested range rows of `get_daily_summaries` before
`flatten_daily_summary`), `weight` (`dailyWeightSummaries[].latestWeight`, grams; the collector stores the
object as a one-element list, `preserve_weight_response`) and
`activities` (list keys named "observed" in the `garmin_activity_mapping.py` section). The sources are the
"observed" notes of this map and the test payloads shaped after the sanitized answers
(`tests/test_garmin_personal_transport.py`, `tests/test_garmin_wellness_history.py`).

#### Weight and body fat (`weight`, `weigh_ins`, `weighIns`)

First truthy section wins (`weight_payload`: `weight`, `weigh_ins`, `weighIns`). `_WeightWalk` visits every mapping
(depth 20, 2000 visits, 500 list items, keys `minweight`/`maxweight`/`weightdelta`, the body-fat equivalents and `totalaverage` not
entered); a record's day is the first present of `calendarDate` → `summaryDate` → `date` → `timestampGMT` →
`timestamp` (`WALK_DATE_KEYS`), inherited from the nearest dated ancestor when absent. Observed
`garmin_personal_weight_range` (`dailyWeightSummaries[].latestWeight`, plus `totalAverage` and `nextDateWeight`
objects: `totalAverage` (#2467), `previousDateWeight` and `nextDateWeight` (#3718) are not entered, so they map nothing and report no issue; the latter two are readings outside the requested range that the stored envelope merges across fetches. Each item of a reading or daily-summary list is walked with its own visit budget, #3718).

| Canonical field | Provider key(s) | Unit / conversion | Notes |
|---|---|---|---|
| `weight` | `weightKg` → `weight_kg` → `weight`; a nested object is unwrapped via `weightKg` → `weight_kg` → `weight` → `value` | kg. Unit from `unitKey` → `unit` → `weightUnit` (the nested object's unit wins): `gram`/`grams`/`g` divided by 1000, `kilogram`/`kilograms`/`kg` kept, containing `lb`/`pound` multiplied by 0.45359237; unknown or non-text unit is `UNKNOWN_VALUE`. No unit: above 300 is grams; under `latestWeight` or a nested value object a missing unit is grams. Mapper bounds 30 to 300 kg, then canonical 20 to 400. Not rounded | Src `device_measured`; a record with `sourceType` = `MANUAL` is `provider_reported` with `recorded_by` = `manual`. Observed (`latestWeight.weight` is sanitized to 0; the sibling `nextDateWeight`, `totalAverage` and `minWeight` values are floats in grams). `observed_at` as in the common table. Module docstring says kilograms are rounded to two decimals: the code does not round weight (only body fat). |
| `body_fat` | `bodyFat` → `body_fat` → `bodyFatPercent` → `bodyFatPercentage` → `fatPercent` (`GARMIN_BODY_FAT_ALIASES`); nested value `value` → `val` → `amount` | percent. Unit from `bodyFatUnit` → `bodyFatUnitKey` (nested: `unitKey` → `unit` → `bodyFatUnit`): `fraction`/`ratio` times 100, `percent`/`%`/no unit kept, any other `UNKNOWN_VALUE`. Mapper bounds 2 to 70, rounded to 2 decimals, canonical 1 to 80 | Same source/provenance rules as weight; date issues are reported once through the weight walk when the record also holds a weight. Observed (`latestWeight.bodyFat`). |
| `body_water`, `bone_mass`, `muscle_mass`, `visceral_fat`, `metabolic_age`, `physique_rating`, `bmi` (#4799) | `bodyWater`, `boneMass`, `muscleMass`, `visceralFat`, `metabolicAge`, `physiqueRating`, `bmi` of a record that yields a weight | `bone_mass` and `muscle_mass` follow the weight's resolved unit (grams / 1000 for Garmin's range answer, rounded to 3 decimals); the others are stored as given. `null`, empty and `0` are no measure and give no issue; a non-numeric value is `INVALID_NUMBER`. No mapper bounds; canonical bounds as in the kind table | Src `device_measured` (`provider_reported`, recorded by `manual` for a `MANUAL` weigh-in). Same day and `observed_at` as the weight; source record id `<kind>:<day>:<n>` with the weight's `<n>`. The body view and the Coach context read the newest Garmin value and day of each kind within the 91-day body window (`body_composition`). |

#### Daily summary (`daily_stats`)

`flatten_daily_summary` first adds flat aliases for the nested range-endpoint shape (existing flat keys win; `None`
and `""` are dropped; a nested `calories` mapping is removed): `calories.burnedTotal` → `totalKilocalories`,
`calories.burnedActive` → `activeKilocalories`, `calories.burnedResting` → `bmrKilocalories`,
`movement.steps.value` → `totalSteps`, `movement.floorsAscended.value` → `floorsAscended`, `stress.avgLevel` →
`averageStressLevel`. The hydration, intensity-minute and pulse-ox blocks (#4798) have no recorded answer, so
each flat name below also tries likely nested paths, the first present one winning:
`hydration.valueInML` → `hydration.intakeInML` → `valueInML`, `hydration.goalInML` → `goalInML`,
`hydration.sweatLossInML` → `sweatLossInML`, `hydration.activityIntakeInML` → `activityIntakeInML`,
`intensityMinutes.moderate` → `intensityMinutes.moderateMinutes` → `moderateIntensityMinutes`,
`intensityMinutes.vigorous` → `intensityMinutes.vigorousMinutes` → `vigorousIntensityMinutes`,
`intensityMinutes.goal` → `intensityMinutes.goalMinutes` → `intensityMinutesGoal`,
`pulseOx.avgValue` → `pulseOx.average` → `averageSpo2`, `pulseOx.lowestValue` → `pulseOx.lowest` → `lowestSpo2`.
`garmin_summary_keys` in the diagnostics shows the real key tree. Undated wrappers are replaced by their dated descendants (`_daily_stats_records`, 2000 visits,
500 list items). Day = `calendarDate` → `summaryDate` → `date`. All nested paths observed in
`garmin_personal_dailysummaries`.

| Canonical field | Provider key(s) | Unit / conversion | Notes |
|---|---|---|---|
| `steps` | `totalSteps` → `total_steps` → `steps` → `stepCount` → `step_count` | count, rounded to integer (`whole`), bounds 0 to 200000, 0 kept | Src `device_measured`. |
| `floors` | `floorsAscended` → `floors_ascended` → `floors` → `floorsUp` → `floors_up` | count, rounded, bounds 0 to 1000, 0 kept | Src `device_measured`. |
| `daily_energy_total` | `totalKilocalories` → `total_kilocalories` → `totalCalories` → `total_calories` → `calories` | kcal, bounds above 0 to 20000 | Src `provider_reported`; provider total, never estimated; 0 rejected. |
| `daily_energy_active` | `activeKilocalories` → `active_kilocalories` → `activeCalories` → `active_calories` → `activeCaloriesBurned` → `active_calories_burned` | kcal, 0 kept | Src `provider_reported`. |
| `daily_wellness_end` | primary `wellnessChronology.endTimestampLocal` → `wellnessChronology.endTimestampGmt`; aliases `endTimestampLocal` → `endTimestampGmt` → `wellnessEndTimeLocal` → `wellnessEndTimeGmt`. ISO text (a `…Local` value as local clock time, a `…Gmt` or offset value converted) or epoch milliseconds (UTC) | minutes after the record day's local midnight in the profile's timezone, capped at 1,440; unreadable or not after midnight is no value (`wellness_end_minute`) | Src `provider_reported`. Version 26 (#3530). |
| `daily_energy_resting` | `bmrKilocalories` → `bmr_kilocalories` → `bmrCalories` → `bmr_calories` → `restingKilocalories` → `resting_kilocalories` → `restingCalories` → `resting_calories` → `basalMetabolicRateKilocalories` | kcal, 0 rejected | Src `provider_reported`; agg `total`. The collector completes range rows that lack it from the per-day `get_user_summary` (summary keys win on overlap, `_with_resting_energy`). |
| `stress` | `averageStressLevel` | score 0 to 100, 0 kept | Src `provider_reported`; agg `mean`. Garmin's daily mean stress. |
| `hydration_intake`, `hydration_goal`, `sweat_loss`, `hydration_activity_intake` (#4798) | `valueInML` → `hydrationIntakeInML`; `goalInML` → `hydrationGoalInML`; `sweatLossInML`; `activityIntakeInML` | ml, bounds above 0 to 20000, `0` and `null` not measured and skipped silently | Src `provider_reported`; agg `total` (the goal none). Version 30. |
| `intensity_minutes_moderate`, `intensity_minutes_vigorous`, `intensity_minutes_goal` (#4798) | `moderateIntensityMinutes`; `vigorousIntensityMinutes`; `intensityMinutesGoal` | min, bounds above 0 to 1440 (goal 10080), `0` skipped silently | Src `provider_reported`; agg `total` (the goal none). Version 30. |
| `daytime_spo2`, `daytime_spo2_lowest` (#4798) | `averageSpo2`; `lowestSpo2` | percent, bounds 50 to 100, `0` skipped silently | Src `device_measured`; agg `mean` and `minimum`; window `daytime`. Never the night `spo2` / `spo2_lowest` (athlete decision 2026-11-06). Version 30. |

Not mapped: every Garmin section other than `weight` (with its aliases) and `daily_stats` (sleep, HRV, resting and maximum heart rate, readiness, Body Battery, VO2max, thresholds, FTP, heart-rate zones, race predictions, personal records, endurance score, training status and load, performance history, gear: #4866); in the daily summary `jetLag` and every key not named above.

## Locally derived records

No provider payload feeds these modules. They read the canonical session summary (`activity_summaries` over the stored `ActivityRecord` rows, provider precedence as in "Activity summary resolution"), stored thresholds, stored streams and Garmin Body Battery levels, and write `Observation` rows with `provenance.provider` = none, `provenance.source_kind` = `derived`. Evidence: derived from stored canonical data; no payload file applies. Common envelope of the per-session kinds ():

| `Observation` argument | Value |
|---|---|
| `kind` | `MetricKind` per table below |
| `value` | `MetricValue(round(x, 4), kind.unit)`; the unit comes from `kind.unit` |
| `observed_on` | `summary_local_date(summary)`: the session's athlete-local day (summary `started_at_local`, first 10 characters) |
| `observed_at` | summary `started_at` (aware instant, offset as stored) |
| `provenance` | `Provenance(provider=None, source_kind=SourceKind.DERIVED, source_record_id=<canonical session id>, recorded_by=<summary recorded_by, else unknown>, retrieved_at=None, label="derived")` |
| `sport` | summary `sport` |
| `method`, `method_version`, `input_fingerprint` | module constants below; the fingerprint is a SHA-256 hex (`fingerprint_inputs`) |
| `aggregation`, `period` | not set (none) |

Stored extras: row column `mapper_version` = the module's method version, column `owner_record_id` = the session id, and `details.derivation` = the module's derivation object (see "Observation storage and lifecycle"). Natural key: `|<kind>|<sport>|session:<session id>|<started_at>`. The bounds of `Observation` apply (`validation.py`); a session whose value (or any of its values in M8) is out of bounds gets no row at all for that pass.

 (the other locally derived module) is documented in the activity detail section ("Locally derived detail"), not here.

### `skinfolds.py`

Status: Live. `backend/athlete/skinfolds.py` is the only producer of skinfold observations (#3099). `SkinfoldService.save` writes one measurement as three observations through `canonical_store.upsert_observation`; a save on the same day first retires that day's active rows, and `SkinfoldService.remove` (confirmed) retires them. Body fat is not stored: `skinfold_on` and the read recompute it with Jackson-Pollock and Siri (`backend/athlete/body_composition.py`) from the folds and the profile's birth year.
Inputs: the athlete's save request (API/UI); no provider payload.

| `Observation` field | Local value | Notes |
|---|---|---|
| `kind` | `skinfold_chest`, `skinfold_abdomen`, `skinfold_thigh` (men) or `skinfold_triceps`, `skinfold_suprailiac`, `skinfold_thigh` (women) | Exactly one protocol per day; any other set of sites: HTTP 400. The sites tell the sex of the protocol. |
| `value` | the median of request `folds_mm[site]` (one to three readings, each rounded to 0.1) in `mm` | 2..80 mm (`SKINFOLD_BOUNDS_MM`); comma decimals allowed. With more than one reading, `details.derivation.readings` keeps them (#3556); a row without them reads as one reading. |
| `observed_on` | request `date` (ISO day, not in the future) | Part of the natural key `|skinfold_<site>|||<day>`. |
| `observed_at`, `sport`, `method`, `aggregation`, `period` | none | |
| `provenance` | `provider` none; `source_kind` = `athlete_entered`; `source_record_id` none; `recorded_by` = `manual`; `retrieved_at` none; `label` = "Lokal" (`LOCAL_LABEL`) | Provider re-projection never retires these rows (it is scoped by provider). |

Stored with `mapper_version` 1 (`MAPPER_VERSION`). The canonical readers skip rows without a provider (except the weights and body fats of `body_entry.py`), so `skinfolds.py` reads its own rows (`provider IS NULL`, `source_kind = 'athlete_entered'`, active).

### `body_entry.py`

Status: Live. `backend/athlete/body_entry.py` is the only producer of weights (#3252) and body fat percentages (#3402) the athlete enters by hand. `BodyEntryService.save` writes one observation through `canonical_store.upsert_observation`; a save on the same day first retires that day's active entered row of the same metric, and `BodyEntryService.remove` (confirmed) retires it. `WEIGHT_ENTRY` and `BODY_FAT_ENTRY` name the metric, the request key and the unit.
Inputs: the athlete's save request (API/UI); no provider payload.

| `Observation` field | Local value | Notes |
|---|---|---|
| `kind` | `weight` (`WEIGHT_ENTRY`) or `body_fat` (`BODY_FAT_ENTRY`) | |
| `value` | request `kg` in `kg` or `pct` in `%`, rounded to 0.1 | 30..300 kg or 2..70 % (the body readers' range, #3418); comma decimals allowed. |
| `observed_on` | request `date` (ISO day, not in the future) | Part of the natural key `|weight|||<day>` or `|body_fat|||<day>`. |
| `observed_at`, `sport`, `method`, `aggregation`, `period` | none | |
| `provenance` | `provider` none; `source_kind` = `athlete_entered`; `source_record_id` none; `recorded_by` = `manual`; `retrieved_at` none; `label` = "Lokal" (`local_provenance`) | Provider re-projection never retires these rows (it is scoped by provider). |

Stored with `mapper_version` 1. `canonical_store.current_observation_rows` serves these rows for the metrics in `ENTERED_METRICS` (weight and body fat), so the canonical readers see them: the current weight and body fat take them under Körper's rules (`backend/athlete/body_records.py`, #3640), where an entry wins its day over a provider value, the body history puts them into the one series of their metric, where they win their day over Garmin's value (#3464), the energy weigh-ins and body fats take them over a provider value of the same day, and the formula rows take an entered body fat after the skinfolds and before a device or scale (#3402).

## Observation storage and lifecycle

Code: `backend/db/canonical_store.py`; replay in ; ingest in `backend/sync/canonical_ingest.py`.

- Table `observations`: one row per natural key `provider|metric|sport|series|(observed_at or observed_on)` (`observation_natural_key`); empty parts are empty strings. `series` is `athlete` (Intervals.icu athlete profile weight/eFTP/body fat/sport-less VO2max) or `session:<id>` (the eleven local per-session kinds `session_load`, `intensity_factor`, `efficiency_factor`, `variability_index`, `mechanical_work`, `aerobic_decoupling` and the five `activity_weather_*` kinds: `SESSION_SERIES_KINDS`), else empty.
- Columns: `metric`, `value`, `unit`, `source_kind`, `recorded_by`, `provider` (NULL for derived), `source_record_id`, `sport`, `observed_on`, `observed_at`, `retrieved_at`, `label`, `mapper_version`, `method`, `aggregation`, `details` (JSON: `context`, `method_version`, `input_fingerprint`, `period`, `derivation`), `state`, `owner_record_id`.
- Write (`upsert_observation`): insert, or update by natural key when any column differs (then `UPDATED`; identical = `UNCHANGED`). The row always becomes `active` again. `fill_only` (history fills) never replaces an active row of another source record at the same or a newer `mapper_version`.
- State (`ProjectionState`): `active` / `retired`. Retiring never deletes: the row stays for history, backups and export, and a later write of the same key makes it `active` again.
- Owner: provider observations carry the raw `provider_records.source_record_id` that produced them in `owner_record_id`; local derived rows carry the session id or `night:<date>`.
- Provider retirement: each ingest plan first calls `retire_unemitted_observations(provider, scopes)`: every active row an owner holds on the days it covers (its own day plus the days it emits) whose key the plan no longer emits becomes `retired`, so a value the provider drops or empties disappears from reads without being deleted. A plan that lacks the owner's raw record (failed or skipped fetch) leaves its rows alone. Garmin raw records that leave the sync window retire their window rows (`garmin_store._retire_window_observations`).
- Replay (`canonical_backfill`): an active raw record whose `mapped_version` is below its mapper's current version (or every record after a time-zone change, `reproject_all`) is mapped again from the stored payload; the rows are rewritten in place with the new `mapper_version`, the owner's no-longer-emitted rows are retired, then `mapped_version` advances in the same transaction.
- Reads: provider reads (`current_observation_rows`) return only `active` rows at each provider's current mapper version (plus the pending older window while a replay runs) and never rows without a provider; local derived rows are read with `derived_observation_rows` (by `method`, optional owners) and `derived_daily_sums` (only owners that are live sessions).
- Local derived rows are not replayed from raw records: their stage recomputes on a changed `input_fingerprint` or `method_version` and calls `retire_derived_observations(method, keep, owner)`; `local_load` writes every session each pass, `session_metrics` only changed ones, `morning_battery_service` the one night of the refresh.

## Known gaps

State of the code when this map was written.

### Data the app does not hold

- **Streams, laps, zones and FIT files**: none is stored; `garmin_activities` keeps the list summary only (schema v36, #4866).
- **Garmin ride and strength list rows**, and every Garmin family without a file in the payload set, are documented through synthetic fixtures only (see "Wire fixtures and their shape source").
- **Metric kinds nothing produces:** the kinds marked "unproduced by providers" in the "Status" column of "Metric kinds" are retained as vocabulary for stored rows. Kinds stored for export that no reader uses: see the "Status" column of "Metric kinds".
