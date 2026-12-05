# M9 — LT1 pace and power from own steady sessions

- **Card:** M9
- **Card version:** 2
- **Method ID:** pace-at-heart-rate-v3 and power-at-heart-rate-v2 (v3 and v2 only reword the reasons in German, Herzfrequenz and Pace, #3981; the numbers of v2 and v1 are unchanged), read by `backend/performance/pace_at_hr.py:output_at_heart_rate` (#2427)
- **Status:** implemented; LT1 origin `own_sessions` in `backend/performance/current_metrics.py:first_thresholds`
- **Classification:** model estimate
- **Literature checked:** 2026-11-12
- **Review:** released 2026-11-12 (athlete)

## Target construct

The running pace and the cycling power that belong to the athlete's LT1 heart
rate, read from the athlete's own steady sessions. The LT1 heart rate itself
is not derived here: it keeps its precedence (measured, adopted DFA-α1
estimate, else 85 % of the threshold HR, shown as "Standardwert"). The value
replaces a population stand-in (88 % of the threshold speed, 75 % of the FTP) with the athlete's own heart-rate to
output relation. It is not a lactate or ventilatory threshold measurement.

Athlete decisions (2026-11-12, #2427): pace and power at the LT1 heart rate,
no heart-rate value from decoupling; read in a direct heart-rate band, no
regression; precedence own sessions > fixed share; labelled by origin
("aus eigenen Einheiten", "Standardwert") without a "Schätzung" qualifier
(#3297).

Athlete decision (2026-11-22, #3915, superseding #2427 for this): the top of a
zone 2 is no LT1 source for heart rate, pace or power. A watch's five-zone
effort scheme has an "easy" top that is not a threshold, and the pace read at
that heart rate was correspondingly slow. The same LT1 heart rate drives the
display, the default easy cap (84 % below the 85 % stand-in), and the
low/moderate split of the 3-zone bands.

Athlete decision (2026-12-05, #4526): planned units only. The own LT1 power
(ride) or pace (run) of the unit's day, a future day's of today, read from the
sessions up to that day, splits the low/moderate band of planned power and
pace steps and of a stepless unit's planned intensity, as a share of the FTP
or the threshold speed in effect (40 to 100 %, else the fixed share);
`backend/planning/planned_unit_load.py:own_output_share`. The planned
distribution names the basis (`lt1_basis_seconds`). Recorded sessions keep
their stored power bands at the fixed share, so nothing is recomputed.
Only the plan checks, the planning brief and the planned distribution read
it, from one estimator, so the load checks (hard and tempo-hard units) split
at the same share as the distribution. They read only stored session
curves, never computing one (a session without a stored curve counts as
none), and a unit more than 30 days back (a read window past 90 days) keeps
the fixed share. The activity details, the effective cap, the Coach's
session report, the session focus backfill, and the hard-session rule
outside a plan check (`session_focus.py:is_hard` without computed values, as
in the adaptive replan and calendar checks) keep the fixed share.

The heart-rate LT1 share (#4578) is one source too: the plan guard's load
checks read `PlannedUnitEstimator.lt1_share`, the share the distribution
applies to the same unit, through `LoadThresholds.lt1_share`. A
`LoadThresholds` without it (the plain thresholds of the run threshold HR, the
heart-rate references) keeps the fixed share.

## Formula and units

1. **Run profile** (`pace-at-heart-rate-v3`, numbers unchanged since v2): seconds, distance and
   squared speed per 5 bpm heart-rate bin of steady, flat-ish samples after a
   10-minute warm-up; grade-adjusted speed (R44) where a slope is known.
2. **Ride profile** (`power-at-heart-rate-v2`, numbers unchanged since v1): seconds, work (J) and squared
   power per 5 bpm heart-rate bin after a 10-minute warm-up. Each heart-rate
   sample is paired with the mean power of the 60 s before it, once at least
   54 s of that minute are recorded (so the first minute after a pause or gap
   does not count); samples whose own power is zero (coasting) do not count.
3. **Band:** the 10 bpm band of two 5 bpm bins whose centre is nearest to the
   LT1 heart rate `h`: `low = 5 × round((h − 4.5) / 5)`, band `low` to
   `low + 9` bpm.
4. **Per session:** time-weighted mean output in the band, `v = Σd / Σt` (m/s)
   or `P = ΣW / Σt` (W), when the band holds at least 600 s with a coefficient
   of variation of at most 0.15.
5. **Value:** the median over the qualifying sessions; run pace
   `1000 / median(v)` in s/km, ride power `median(P)` in W, both rounded to
   whole units in `first_thresholds`.

## Sources

- **LT1 definition and its correspondence with the first ventilatory
  threshold:** R54; three-zone model with LT1/VT1 as the boundary of the easy
  zone: R55.
- **Cardiovascular drift**, the reason for the warm-up exclusion and for the
  rejection of a drift-derived heart rate: R32, R34; hydration R33.
- **Grade adjustment:** R44.
- **Decoupling as a field test of the aerobic threshold:** vendor text V3, V4;
  no peer-reviewed validation against lactate or gas exchange was found, so it
  is not used here.

## Population and reference measurement

- R54: review of laboratory lactate threshold concepts in endurance athletes.
- R55: descriptive review of elite endurance athletes' intensity distribution.
- No study validates pace or power at an LT1 heart rate read from uncontrolled
  field sessions against a laboratory LT1.

## Protocol and data window

- Ride and run sessions of the last 60 days with full-resolution streams,
  merged as in the session curves (`backend/performance/mean_max_curve.py`);
  e-bike rides, commutes, warm-ups and cool-downs are left out
  (`TrainingProfileSelectionService.curve_records`).
- Runs road and track only (trail excluded). Outdoor sessions first; indoor
  (treadmill, trainer, virtual) sessions only when fewer than three outdoor
  sessions qualify, for runs and rides alike (rides: product assumption,
  heat raises the heart rate indoors).
- Computed at read time from the in-memory session curves; nothing is stored.

## Measurement error and uncertainty

- Heart rate at a given output rises with heat (R34, R35), fluid loss (R33)
  and fatigue; the median over sessions damps but does not remove this.
- Wrist optical heart rate lags and drifts more than a chest strap; the
  recording device is not checked.
- The band may sit up to 2.5 bpm off the LT1 heart rate because the stored
  bins are 5 bpm wide.
- The error of the LT1 heart rate itself (the fixed share) carries
  over fully; a value read at a stand-in heart rate is no better than that
  stand-in.
- No uncertainty interval is shown.

## Bias and transferability

- Sessions are the athlete's own choice: if steady sessions cluster away from
  the LT1 heart rate, no value results rather than a biased one.
- Treadmill speed is uncalibrated; it counts only without enough outdoor runs.
- Outdoor ride power at a heart rate depends on terrain only through power,
  not speed, so wind and gradient do not bias it.

## Deviations from the studied procedure

- The literature determines LT1 in a stepwise laboratory test; this method
  never determines LT1 and only maps a given LT1 heart rate onto output from
  field sessions.
- The band is quantised to the 5 bpm bins of the existing pace-at-heart-rate
  profile instead of the decided 5 bpm below to 4 bpm above the LT1 heart
  rate.

## Minimum data and stop rules

- An LT1 heart rate and an LT2 value of the sport must exist (no LT1 without
  LT2).
- At least 3 sessions, each with at least 600 s in the band and a coefficient
  of variation of at most 0.15; otherwise no value, and the fixed share
  applies.
- Ride profile: at least 30 minutes of recording with power and heart-rate
  streams; run profile: the rules of `pace-at-heart-rate-v3`.

## Numeric rules

| Rule | Value | Tag | Rationale |
| --- | --- | --- | --- |
| Data window | 60 days | product assumption | Same window as the DFA-α1 estimate (`first_threshold_estimate.py:ESTIMATE_DAYS`); one training state. |
| Minimum sessions | 3 | product assumption | Same minimum as the DFA-α1 estimate and the session comparison of pace at heart rate. |
| Band width | 10 bpm (two 5 bpm bins) | product assumption | `pace_at_hr.py:BIN_BPM`, `BAND_BINS`; athlete decision 2026-11-12. |
| Minimum time in band per session | 600 s | product assumption | `pace_at_hr.py:MIN_BAND_S`. |
| Maximum output variation in band | coefficient of variation 0.15 | product assumption | `pace_at_hr.py:MAX_SPEED_CV`, also applied to power; for power confirmed 2026-11-13 (#2535: 6 of 7 outdoor and 2 of 2 indoor rides of 60 days qualify, a looser limit adds at most one). |
| Warm-up exclusion | 600 s | source | Drift starts 10-20 min into exercise (R32, R34). |
| Power smoothing before pairing with heart rate | 60 s | product assumption | Heart rate trails a power change by up to about a minute; `pace_at_hr.py:POWER_SMOOTH_S`. |
| Flat-ground limit for runs | 3 % grade | product assumption | `pace_at_hr.py:FLAT_GRADE_PCT`; grade adjustment from R44. |

## Allowed statements

- "LT1 pace 5:32 /km, an estimate from your own steady runs at the LT1 heart
  rate of 146 bpm (Standardwert, 85 % of your threshold heart rate)."
- "No LT1 power from your rides yet: fewer than three steady rides near
  131 bpm in the last 60 days."

## Forbidden statements

- The value as a measured, laboratory or validated LT1.
- An LT1 heart rate derived from this method or from decoupling.
- A fitness trend from a change of this value (use pace at heart rate, M8).
- Zone changes made automatically from this value.

## Open points

- No comparison with a laboratory or field LT1 test of this athlete yet; a
  step test with lactate or a DFA-α1 ramp would check it.
- The session curve memo is held twice (public state and training reports)
  until the composition shares one reader.

<!-- BEGIN GENERATED CONSTANTS -->
## Code constants

| Constant | Value | Module | Code comment |
| --- | --- | --- | --- |
| `VO2MAX_UNIT` | `'ml/kg/min'` | `backend/performance/current_metrics.py` |  |
| `LOCAL_SOURCE_LABEL` | `'Lokal'` | `backend/performance/current_metrics.py` | The label of a locally confirmed zone configuration's value. |
| `PROFILE_SOURCE_LABEL` | `'Manuell'` | `backend/performance/current_metrics.py` | The label of a profile value. |
| `CURRENT_WEIGHT_LABEL` | `'aktuell'` | `backend/performance/current_metrics.py` | The weight is the weigh-in line's value, not one weigh-in (#3551, #3640). |
| `METHOD` | `'pace-at-heart-rate-v3'` | `backend/performance/pace_at_hr.py` | v2: treadmill and virtual runs are flat and never grade-adjusted. v3: the reasons name Herzfrequenz and Pace (#3981); the numbers are unchanged. |
| `WARMUP_S` | `600` | `backend/performance/pace_at_hr.py` |  |
| `MIN_DURATION_S` | `1800` | `backend/performance/pace_at_hr.py` |  |
| `BIN_BPM` | `5` | `backend/performance/pace_at_hr.py` |  |
| `BAND_BINS` | `2` | `backend/performance/pace_at_hr.py` |  |
| `FLAT_GRADE_PCT` | `3.0` | `backend/performance/pace_at_hr.py` |  |
| `MIN_FLAT_SHARE` | `0.8` | `backend/performance/pace_at_hr.py` |  |
| `MIN_BAND_S` | `600` | `backend/performance/pace_at_hr.py` |  |
| `MAX_SPEED_CV` | `0.15` | `backend/performance/pace_at_hr.py` |  |
| `MIN_SESSIONS` | `2` | `backend/performance/pace_at_hr.py` |  |
| `SCOPE` | `'Pace in a fixed heart-rate band on steady, flat-ish outdoor or indoor runs after a 10-minute war... (sha256 7624bc98)` | `backend/performance/pace_at_hr.py` |  |
| `POWER_METHOD` | `'power-at-heart-rate-v2'` | `backend/performance/pace_at_hr.py` | v2: the reasons name Herzfrequenz (#3981); the numbers are unchanged. |
| `POWER_SMOOTH_S` | `60` | `backend/performance/pace_at_hr.py` | The heart rate trails power by up to a minute: each heart-rate sample is paired with the mean power of the minute before it. |
| `LT1_DAYS` | `60` | `backend/performance/pace_at_hr.py` |  |
| `LT1_MIN_SESSIONS` | `3` | `backend/performance/pace_at_hr.py` |  |
| `RIDE_COVERAGE_CV_LIMITS` | `(0.15, 0.2, 0.25)` | `backend/performance/pace_at_hr.py` | Variation limits the ride coverage count compares (#2535). |
| `COMPARE_DAYS` | `42` | `backend/performance/pace_at_hr.py` |  |
| `MIN_COMPARABLE` | `3` | `backend/performance/pace_at_hr.py` |  |
<!-- END GENERATED CONSTANTS -->
