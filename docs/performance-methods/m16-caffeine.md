# M16 — Caffeine proposal for a race

- **Card:** M16
- **Card version:** 1
- **Method ID:** race-caffeine-v1 (#4676)
- **Status:** implemented (`backend/planning/race_caffeine.py`), awaiting athlete review
- **Classification:** model estimate
- **Literature checked:** 2026-12-06
- **Review:** blocked

## Target construct

A proposed amount and timing of caffeine for one race, from the athlete's
current body weight and the race's expected duration. It is a dose rule from
position-stand ranges, not a measured need, not advice for an individual's
health and not a performance prediction. Nothing enters the race plan until the
athlete confirms it in the app (athlete decision B, 2026-12-05).

Label everywhere: proposal from a rule, confirmed by the athlete.

## Formula and units

`race-caffeine-v1` (`backend/planning/race_caffeine.py`, `propose`):

- Weight: the resolved current body weight of the race plan (kg), with its
  source. Without a weight there is no proposal (`no_weight`).
- Standard dose: 3 mg/kg x weight, rounded to the nearest 10 mg, 60 min before
  the start.
- Long race: for an expected duration of 2 h or more (target time, else
  expected duration, as in the race plan) a late dose of 1.5 mg/kg x weight,
  rounded to the nearest 10 mg, is added and shown with its range of 1 to
  2 mg/kg in mg. It falls after two thirds of the expected duration, rounded to
  5 min.
- Limit: the doses together may not exceed 6 mg/kg x weight. A proposal stays
  at 3 + 2 = 5 mg/kg at most; an entered or changed line above 6 mg/kg is
  refused with 400.
- Flag: a dose above 200 mg is marked `above_efsa_single_dose`; the app shows
  the EFSA note as information.
- Worked example: 70 kg and a 3:30 h marathon: 210 mg 60 min before the start
  (flag set, above 200 mg) and 110 mg (range 70 to 140 mg) 140 min after the
  start; 420 mg is the limit.
- Storage: the confirmed line (`doses`, `weight_kg` of the confirmation,
  `mg_per_kg`) is one `kv` row per competition (`race_caffeine:<competition id>`)
  with a change-history entry, so it can be changed, removed and undone. It is
  carried by the race plan, the race readiness and the MCP `race` context pack;
  the supplements skill tells the client to quote it and never to compute a dose.

## Sources

Guest et al. 2021 (R92, ISSN position stand): 3-6 mg/kg body mass improved
exercise performance consistently, the minimal effective dose may be as low as
2 mg/kg, doses such as 9 mg/kg bring more side effects without a need for them,
and 60 min before exercise is the most common timing. Grgic et al. 2020 (R93,
umbrella review of 21 meta-analyses, online 2019): caffeine went with better
aerobic endurance and other outcomes, larger for aerobic exercise, with mostly
moderate evidence quality. Spriet 2014 (R94): low doses (about 200 mg, under
3 mg/kg) before or during exercise can improve performance, are individual in
effect and should be tested in training and competition. The late 1-2 mg/kg
dose, its timing and the 2 h threshold are the app's rule, not a result of
these sources. EFSA 2015 (R95): single doses up to 200 mg and
up to 400 mg a day from all sources are no safety concern for healthy adults
(taken from the athlete's decision text; the opinion was not readable).

## Population and reference measurement

The position stand and the umbrella review pool studies mostly of young,
healthy men; the umbrella review says so. Nothing was validated for this
athlete, a race of this length or the late-dose timing.

## Protocol and data window

The current weight at the moment of the proposal or confirmation and the
expected race duration. The proposal is recomputed on every read; only a
confirmation stores a line and the weight it used.

## Measurement error and uncertainty

The weight carries its own measurement error. Rounding to 10 mg changes a dose
by at most 5 mg (about 0.07 mg/kg at 70 kg). The response to caffeine differs
between people, so the amount is a starting point, not an optimum.

## Bias and transferability

- Most studies are on young men; women, older athletes and people who drink
  caffeine daily may respond differently.
- The position stand's studies mostly dose once before exercise; late doses
  are not described by a source here; the late dose and its timing are the
  app's rule.
- Gels, drinks, gum and coffee differ in how fast caffeine arrives; the app
  does not know the form.
- A long race and an evening start can reach into sleep time; the app does not
  know the athlete's sleep plan.

## Deviations from the studied procedure

- The studies fix one dose per protocol; the app proposes two for a long race.
- The 2 h threshold, the late timing (two thirds of the duration) and the
  1.5 mg/kg late dose are the app's rules; no source names them.
- The proposal rounds to 10 mg; the studies dose to the gram of body mass.

## Minimum data and stop rules

- No weight: no proposal and no confirmation.
- A manual or edited line above 6 mg/kg is refused; nothing is stored. A
  confirmed line is read against today's weight (`confirmed_now`); if the
  weight dropped so that it exceeds 6 mg/kg, it is flagged, never changed.
- The app never raises a confirmed line on its own, never suggests more than
  the proposal, and never writes caffeine to a provider or a calendar.
- No statement about health, a medical condition, medication, pregnancy or
  tolerance is made.

## Numeric rules

| Rule | Value | Tag | Rationale |
| --- | --- | --- | --- |
| Standard dose | 3 mg/kg, 60 min before the start | source | The lower end of the 3-6 mg/kg range and the usual timing of R92; Spriet R94 supports about 3 mg/kg (200 mg). |
| Late dose | 1-2 mg/kg shown, 1.5 mg/kg proposed | product assumption | Low doses before or during exercise can help (R94); the late dose, its range and the proposed middle are the app's rule and the athlete's decision (2026-12-05), no source gives them. |
| Total limit | 6 mg/kg | source | The top of the position stand range (R92); an entry above it is refused. |
| Long race | expected duration of 2 h or more | product assumption | A late dose is only for long events; the threshold is the app's rule beside the carbohydrate steps of the race plan, no source names it. |
| Late timing | after two thirds of the expected duration, 5 min steps | product assumption | No source gives a minute; late in the event. |
| Rounding | nearest 10 mg | product assumption | A sensible unit for tablets, gels and drinks. |
| EFSA single dose | 200 mg | source | No safety concern for healthy adults (R95); shown as information and flagged, not a limit of the app. |

## Allowed statements

- "Proposal: 210 mg 60 min before the start (3 mg/kg of 70 kg); a single dose
  above 200 mg, EFSA 2015 sees no safety concern up to 200 mg for healthy adults."
- "Test this amount in training first; the response is individual."
- "A late dose or an evening start can disturb sleep."
- "Your confirmed line is 210 mg 60 min before the start."

## Forbidden statements

- Any dose beyond the app's proposal or above 6 mg/kg, or a dose computed by
  the client.
- A promise of better performance, or that caffeine is safe for this athlete.
- Advice on medication, pregnancy, heart or blood-pressure conditions.
- Calling the proposal measured, or the late-dose timing a study result.

## Open points

- Athlete review of this card before release.
- The EFSA opinion itself and the full text of the position stand were not
  read; the single-dose and daily limits come from the athlete's decision text.
- The late-dose timing (two thirds of the expected duration) and the 2 h
  threshold are product rules awaiting the athlete's review.

<!-- BEGIN GENERATED CONSTANTS -->
## Code constants

| Constant | Value | Module | Code comment |
| --- | --- | --- | --- |
| `METHOD_VERSION` | `1` | `backend/planning/race_caffeine.py` |  |
| `ENTITY_TYPE` | `'race_caffeine'` | `backend/planning/race_caffeine.py` |  |
| `KEY_PREFIX` | `'race_caffeine:'` | `backend/planning/race_caffeine.py` |  |
| `PRE_MG_PER_KG` | `3` | `backend/planning/race_caffeine.py` | Caffeine per kg body weight: the standard dose and the late range. |
| `LATE_MG_PER_KG` | `(1, 2)` | `backend/planning/race_caffeine.py` |  |
| `LATE_PROPOSED_MG_PER_KG` | `1.5` | `backend/planning/race_caffeine.py` |  |
| `MAX_MG_PER_KG` | `6` | `backend/planning/race_caffeine.py` | The upper limit of all doses together; a manual entry above it is refused. |
| `PRE_MINUTES_BEFORE_START` | `60` | `backend/planning/race_caffeine.py` |  |
| `LONG_RACE_S` | `2 * 3600` | `backend/planning/race_caffeine.py` | A race counts as long from this expected duration (the app's rule, no source names it; the carbohydrate rules turn to long-race amounts after 2.5 h). |
| `LATE_AFTER_SHARE` | `2 / 3` | `backend/planning/race_caffeine.py` | The late dose falls after this share of the expected duration, rounded to 5 minutes (the app's rule, no source gives a minute). |
| `ROUND_MG` | `10` | `backend/planning/race_caffeine.py` |  |
| `ROUND_MINUTES` | `5` | `backend/planning/race_caffeine.py` |  |
| `EFSA_SINGLE_DOSE_MG` | `200` | `backend/planning/race_caffeine.py` | EFSA 2015: single doses up to 200 mg are of no safety concern for healthy adults. |
| `SOURCE` | `'ISSN 2021 · Spriet 2014 · EFSA 2015'` | `backend/planning/race_caffeine.py` |  |
| `KINDS` | `('pre', 'late')` | `backend/planning/race_caffeine.py` |  |
<!-- END GENERATED CONSTANTS -->
