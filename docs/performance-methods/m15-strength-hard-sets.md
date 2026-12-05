# M15 — Weekly hard sets per body region

- **Card:** M15
- **Card version:** 1
- **Method ID:** strength-hard-sets-v1 (#4589)
- **Status:** implemented (`backend/activities/strength_progress.py`), awaiting athlete review
- **Classification:** descriptive statistic
- **Literature checked:** 2026-12-05
- **Review:** blocked

## Target construct

How many working sets of strength training the athlete did in each calendar
week for the legs, the pushing muscles, the pulling muscles and the trunk, and
how many the plan held for the same week. It is a count of sets, not strength,
muscle gain, training load, effort or readiness. There is no estimated 1RM, no
tonnage and no strength load (athlete decision, 2026-12-05).

Label everywhere: derived value, not measured.

## Formula and units

`strength-hard-sets-v1` (`backend/activities/strength_progress.py`, `hard_sets`):

- Unit: sets per ISO week (Monday to Sunday of the local start date of the
  session) and region. Regions: `legs`, `push`, `pull`, `core`, `other`.
- Done: every executed set of a completed strength session counts as one hard
  set, except warm-up sets. The sets come from the session's stored set list
  (Garmin exercise sets, else the FIT set messages) as the summary of
  `backend/activities/strength_sets.py` groups them by Garmin exercise
  category. Rest sets are not sets. Bodyweight sets and timed holds count as
  sets; so do sets without reported reps.
- Planned warm-ups in the executed sets: the pushed Garmin workout records its
  planned warm-up sets first, as ordinary sets of the same category. For a
  session with a unit planned on its day (the structure as trained, the first
  such unit), the plan comparison's rule is applied per category, planned
  exercises in plan order: of each exercise the first
  `min(warm-up sets x sides, max(0, executed - planned working sets))` executed
  sets of its category are warm-ups; they leave the hard sets and join
  `warmup_sets`. A skipped warm-up therefore costs no working set.
- Region of a set: the explicit table below, by its Garmin exercise category.
  The result carries the table (`mapping`) for the UI.

  | Region | Garmin exercise categories |
  | --- | --- |
  | legs | squat, deadlift, lunge, leg_curl, calf_raise, hip_raise, hip_swing, hip_stability, olympic_lift, plyo |
  | push | bench_press, push_up, shoulder_press, lateral_raise, flye, triceps_extension |
  | pull | pull_up, row, curl, shrug, hyperextension |
  | core | core, crunch, sit_up, plank, leg_raise, chop |
  | not counted (warm-up) | warm_up |
  | other (named, never guessed) | every other category: total_body, carry, shoulder_stability, cardio, run, other, and sets whose category the provider did not recognize |

- Planned: the sets of every planned unit's `strength_structure` in the week,
  by the Garmin category of each planned exercise (the same catalogue
  resolution as the plan comparison): `sets`, twice for a per-side exercise.
  Planned warm-up sets (`warmup`) are not part of it. A planned exercise whose
  category cannot be resolved counts in `other`.
- `other` is a bucket, not a region. Its category and exercise names appear per
  week under `unmapped` (at most 10), so nothing is hidden or reassigned.
- Output per week: `week_start`, `done` and `planned` (sets per region and
  `other`), `warmup_sets` (warm-up sets that did not count), `sessions_without_sets`
  (strength sessions without a stored set list), `unmapped`. Analyse › Kraft
  (`/api/analysis/strength`, key `hard_sets`) gives the weeks of its period
  with the category table; the planning brief (`strength_progress.hard_sets`)
  gives the last three weeks, this one and the next, without the table. The
  brief reads the planned units of the last 120 days through the future; where
  no unit before today is known, earlier weeks have `planned: null` and the
  running week `planned_partial: true`. Analyse › Kraft marks its running week
  `planned_partial` too (its days are still to come); the UI does not mark a
  `planned_partial` week as missed.
- Worked example: a session with 3 squat sets, 2 warm-up sets of the category
  `warm_up`, 4 row sets and 3 sets of an unrecognized exercise `ABC_EXERCISE`:
  `legs` 3, `pull` 4, `other` 3 (`unmapped`: `ABC_EXERCISE`), `warmup_sets` 2.
  A plan of 4 sets squat and 3 sets per side lunge in the same week plans
  `legs` 10.

## Sources

Weekly sets per muscle group are the dose measure of the resistance-training
volume literature. The meta-regression of 15 studies (34 treatment groups) by
Schoenfeld et al. 2017 (R90) found more muscle gain with more weekly sets, an
increase in effect size of 0.023 per additional set. The systematic review of
Baz-Valle et al. 2022 (R91) found no difference between moderate and high
volume for the quadriceps and a benefit of high volume for the triceps, and
named 12-20 weekly sets per muscle group as a possible standard
recommendation. Both support counting weekly sets per muscle region as a dose.
Neither tested this region grouping, Garmin exercise categories, or sets
without a measured effort; the grouping and the "every working set counts" rule
are product rules. No target band is applied or shown.

## Population and reference measurement

None for the count. The cited reviews pool resistance-training studies in
which the authors counted sets per muscle group (abstracts only were read).
Nothing was validated against the Garmin categories or this athlete.

## Protocol and data window

Executed sets as stored from the Garmin watch exercise-set recognition or the
FIT file (see `strength_sets.py`). Garmin's recognition or the athlete's
correction in Connect decides each set's category. The window is the ISO weeks
shown; a week without sessions counts 0.

## Measurement error and uncertainty

The number of sets comes from the watch's set detection and has no error
figure in this register. A wrongly recognized exercise puts its sets in the
wrong region or in `other`. Garmin's catalogue for a planned exercise is a
lookup, not a measurement.

## Bias and transferability

- Every working set counts the same: no per-set effort (RPE or reps in
  reserve) is recorded, so sets far from failure count as much as hard ones.
  "Hard set" is the name of the unit in the literature, not a measured effort.
- Warm-up detection depends on the provider: Garmin and FIT store only active
  and rest sets, so a set the provider (or the athlete in Connect) puts in the
  category `warm_up` is left out, and so are the warm-up sets the app planned
  and pushed (they come first, as ordinary sets of the category, see the rule
  above). A warm-up the athlete did on top of the plan, or in a session without
  a unit planned that day, counts as a hard set.
- Bodyweight sets, timed holds and carries count as sets of their category
  like weighted sets; a set of 5 seconds equals a set of 12 reps.
- A compound exercise trains several regions; each set counts in one region
  only (deadlift in legs, row in pull, bench press in push). Muscle groups
  inside a region (quadriceps against hamstrings, biceps against back) are not
  separated, so a region total does not give a per-muscle dose.
- Hyperextension counts as pull; shoulder stability, total body and carries
  are not assigned to any region.
- Supersets, drop sets and cluster sets are counted as the watch records them.

## Deviations from the studied procedure

- The studies count sets per muscle group taken to near failure; this method
  counts sets per region without any effort criterion.
- The studies assign sets to muscles by the authors; this method uses a fixed
  table over the Garmin category.
- No recommended range is applied: the comparison is with the plan, not with a
  target band.

## Minimum data and stop rules

- A session without a stored set list contributes no done sets; it is not a
  zero-set session: its week carries `sessions_without_sets` and the UI does not
  mark that week as missed. Planned sets of a unit without `strength_structure`
  are not counted.
- No statement about progress, adequacy or adaptation is made from the counts.
- The count never changes a plan, a session or any load figure; strength stays
  out of TSS and session-RPE load.

## Numeric rules

| Rule | Value | Tag | Rationale |
| --- | --- | --- | --- |
| Hard set | every executed set except warm-up category sets and the planned warm-up sets of the unit planned that day | product assumption | No per-set effort is recorded. Chosen by the athlete (2026-12-05, #4589). The warm-up rule is the plan comparison's (#4453). |
| Regions | legs, push, pull, core, other | product assumption | Four regions of the athlete's training; the table above fixes the Garmin categories. Chosen by the athlete. |
| Dose unit | weekly sets per region | source | Weekly sets are the dose measure of R90 and R91. |
| Week | ISO week, Monday to Sunday of the local start date | product assumption | Same weeks as Analyse › Kraft. |
| Planned sets | `sets` of each planned exercise, doubled per side, warm-up sets excluded | product assumption | Same expectation as the plan comparison (#4453). |
| Unmapped category or exercise | named in `other`, at most 10 names per week | product assumption | Nothing is guessed into a region, nothing is hidden. |
| Brief weeks | 3 earlier, this and the next week | product assumption | Enough to plan the next week without crowding the brief. |

## Allowed statements

- "Last week you did 9 sets for the legs against 10 planned (Garmin, derived,
  not measured)."
- "Every working set counts the same; no effort is recorded, and a warm-up the
  plan did not name counts too."
- "These sets are not assigned to a region: total_body, ABC_EXERCISE."

## Forbidden statements

- "You are growing muscle", "your volume is too low or too high", or any
  statement about adaptation, progress, fatigue or readiness.
- Any 1RM, strength or tonnage figure, or a strength load.
- Calling a set count a measured effort, or assigning an unmapped set to a
  region.
- Comparing the sets with a target band as if it were the athlete's own.

## Open points

- Athlete review of this card before release.
- Regions for total body, carries and shoulder stability are left to the
  athlete's decision.

<!-- BEGIN GENERATED CONSTANTS -->
## Code constants

| Constant | Value | Module | Code comment |
| --- | --- | --- | --- |
| `MAX_SESSIONS` | `6` | `backend/activities/strength_progress.py` |  |
| `MAX_EXERCISES` | `10` | `backend/activities/strength_progress.py` |  |
| `SOURCE` | `'Executed strength sets of completed sessions (Garmin exercise sets, else the FIT set messages); ... (sha256 3efc0851)` | `backend/activities/strength_progress.py` |  |
| `METHOD` | `'strength-hard-sets-v1'` | `backend/activities/strength_progress.py` |  |
| `METHOD_VERSION` | `1` | `backend/activities/strength_progress.py` |  |
| `HARD_SETS_SOURCE` | `"Derived value, not measured: every executed working set of completed strength sessions counts as... (sha256 f6f49b00)` | `backend/activities/strength_progress.py` |  |
| `OTHER_REGION` | `'other'` | `backend/activities/strength_progress.py` |  |
| `MAX_UNMAPPED_NAMES` | `10` | `backend/activities/strength_progress.py` |  |
<!-- END GENERATED CONSTANTS -->
