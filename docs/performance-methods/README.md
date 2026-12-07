# Performance method evidence cards

These cards fix what each local performance or recovery method in Epic S
(#1409) may and may not say before its physiological interpretation is
implemented or released (gate G0, #1424). Code, UI text and Coach context cite
a card by its `Card` ID.

Every named number the derived-metric code fixes is listed, generated from the
code, in [code constants](code-constants.md); each card carries the constants
of its own modules.

| Card | Method | Classification |
| --- | --- | --- |
| [M1](m1-session-rpe-load.md) | Session-RPE load | descriptive statistic |
| [M2](m2-hrv-resting-hr.md) | Personal HRV and resting HR description | descriptive statistic |
| [M3](m3-sleep-duration-timing.md) | Sleep duration, goal shortfall and timing | descriptive statistic |
| [M4](m4-critical-power-speed.md) | Critical Power and Critical Speed | model estimate |
| [M5](m5-smoothed-session-load.md) | Short- and long-term session-RPE load | model estimate |
| [M6](m6-local-tss-load.md) | Local TSS-scale session load and intensity | model estimate |
| [M7](m7-local-fitness-fatigue.md) | Local fitness, fatigue and form | model estimate |
| [M8](m8-local-session-metrics.md) | Local efficiency factor, variability index, work and decoupling | descriptive statistic |
| [M9](m9-lt1-output-own-sessions.md) | LT1 pace and power from own steady sessions | model estimate |
| [M10](m10-dfa-alpha1-first-threshold.md) | First threshold heart rate from chest-strap RR intervals (DFA-α1) | model estimate |
| [M11](m11-activity-energy.md) | Own activity energy, net of resting metabolism | model estimate |
| [M12](m12-adaptive-expenditure.md) | Adaptive daily expenditure from intake and the weight trend | model estimate |
| [M13](m13-body-composition-resting.md) | Body fat from 3-site skinfolds and resting energy from lean mass | model estimate |
| [M14](m14-infection-hint.md) | Early infection hint from night breathing rate, resting HR and HRV | descriptive statistic |
| [M15](m15-strength-hard-sets.md) | Weekly hard sets per body region, done against planned | descriptive statistic |
| [M16](m16-caffeine.md) | Caffeine proposal for a race from body weight | model estimate |

M5 covers the smoothed load curves (#1432). M6 (#1725) replaces provider TSS
with a local load; Banister TRIMP appears only as its heart-rate branch. M7
(#1726) smooths the M6 load into local fitness, fatigue and form in place of
the Intervals.icu CTL, ATL and form.
M9 (#2427) reads LT1 pace and power at the LT1 heart rate from the athlete's
own steady sessions.
M10 (#2131) derives the first threshold heart rate from chest-strap RR
intervals (DFA-α1) per session and as an athlete-level estimate that only the
athlete can adopt into the profile. Passive CP/CS, other TRIMP uses, further
threshold or VO2max estimates, W′ balance and HRV-based recommendations stay
deferred without a card.

Method ids, versions, statuses and limits of the offered methods are
registered in `openspec/specs/performance-and-readiness/spec.md`;
`tests/test_performance_coach_ui_parity.py` checks that Coach and UI show the
same value, status and scope (gate G5, #1433). No observation phase has run;
one needs the athlete's consent with scope and duration fixed in advance.

[Method inputs](inputs.md) records where each card's inputs are stored, how
they reach API, UI and Coach, and which data gaps remain (gate G1, #1425).

## Three separate proofs

1. **Computational correctness:** formula, units, filters and edge cases match
   the card. Synthetic tests prove this level only.
2. **Validity for the intended use:** population, device, protocol and target
   quantity fit this application. Correlation is not agreement; repeatability
   is not validity.
3. **Individual benefit:** the output helps this athlete with a concrete
   decision. A personal observation phase checks plausibility, not general
   effectiveness.

A method can pass level 1 and stay experimental on levels 2 and 3. The level
reached stays visible in API, UI and Coach.

## Card rules

- Each card has the same front block and `##` sections;
  `tests/test_performance_method_cards.py` enforces them.
- Every numeric rule is in the `Numeric rules` table and tagged `source`
  (with an evidence ID) or `product assumption` (with a rationale). Rules
  already in code cite the code location.
- `Review` is `blocked` until the athlete's method review is recorded as
  `released YYYY-MM-DD (athlete)`. Open points block only the affected
  physiological interpretation, not correct and limited descriptive output.
- A method change bumps `Card version` together with the method version in
  code. The language model never selects formulas or parameters. A changed
  number in a method module (a window, seed, coefficient or bound) fails
  `METHOD_NUMBER_PINS` in `tests/test_performance_method_cards.py` until the
  version is bumped, or the pin is renewed with the same version and a reason
  when results do not change (#3894).

## Review procedure

The athlete is the independent method reviewer (decision on #1406,
2026-10-24). A second coding agent checks for contradictions and citation
mismatches but does not replace sports-science expertise. Because the reviewer
is not a sports scientist, a released card covers only this athlete's own use;
it is not a claim of general scientific validation.

1. The implementation author updates the card and the literature check.
2. An independent agent reviews the card against the register and code.
3. The athlete reviews the allowed and forbidden statements and records
   `released YYYY-MM-DD (athlete)` or keeps `blocked` with the open points.

## Literature currency

The register is a targeted evidence overview, not a systematic review.
Publication year, online date and search end differ: R6 searched until
2025-06-20, R15 until October 2024.

Search blocks used on 2026-10-24 (PubMed/PMC, then publisher pages and
repositories):

- `session RPE training load validity 2025 2026`
- `heart rate variability guided training systematic review meta analysis`
- `nocturnal HRV consumer wearable validation 2025`
- `critical power field testing validity 2026`,
  `critical speed field systematic review 2025`
- `sleep athlete consensus`, `sleep regularity index Phillips`
- `acute chronic workload ratio injury meta analysis 2026`

Limits: no full search in Embase, SPORTDiscus or Web of Science. The
correction and retraction check used Crossref update metadata
(`filter=updates:<doi>`) and PubMed `CommentsCorrections`, not the Retraction
Watch database directly. Numbers from full texts were extracted by a fetch tool
and spot-checked, not re-read line by line.

Before implementing a method family, repeat the search, verify DOI metadata and
corrections, and record search date, paths, inclusion reasons and access level
on its card. Older robust original work is not replaced because of age; a
perspective article does not replace a controlled trial.

**Maintenance rule (product assumption):** repeat the literature check before
each methodological release and at the latest 90 days after the last check for
an actively offered method. This is a maintenance decision, not a scientific
deadline, and is not automated.

## Evidence register

Checked 2026-10-24. Access: *abstract* = abstract and metadata only;
*full-text methods* = methods section read; *full text* = whole article read.
For every source the correction check found no erratum, correction or
retraction.

### Funding and declared interests

Checked 2026-10-24 from the publication text. "No statement" means none in the
accessible text, not a declared absence.

| ID | Funding | Declared interests | Relevant industry tie | Access |
| --- | --- | --- | --- | --- |
| R1 | no statement | no statement | unknown | full text (third-party copy) |
| R2 | no statement | no statement | unknown | abstract |
| R3 | AHA and NIH grants (in part) | no statement | no (funding) | full text (author manuscript) |
| R4 | none received | none declared | no | full text |
| R5 | Czech Ministry of Education via university grant | none declared | no | full text |
| R6 | open-access funding only | none declared | no | full text |
| R7 | Finnish Ministry of Education and Culture | none declared | no | full text (author draft) |
| R8 | Spanish ministry grants | one author: one-time fees from PUSH, Inc. and Head's Up Health | yes, minor (wearable and HRV-app vendors) | full text |
| R9 | none received | none declared | no | full text |
| R10 | Air Force Research Laboratory | none declared | no | full text |
| R11 | CNPq scholarship | none declared | no | full text |
| R12 | no specific grant | one author: consulting for Fitbit and sleep, supplement and pharma companies; others: sport-agency grants | yes (wearable maker, one author) | full text (author version) |
| R13 | NIH, NSBRI and others | several authors: equity, royalties or consulting with wearable and sleep-technology makers (e.g. Empatica, Apple, Philips, Actiwatch devices) | yes (wearable and sleep technology) | full text |
| R14 | none received | none declared | no | full text |
| R15 | Shanghai science commission grant | none declared | no | full text |
| R16 | no statement | none declared | no | full text |
| R17 | Engineering research council of Canada | no statement | no | full text (third-party copy) |
| R18 | not applicable (book) | not checked | yes: authors linked to WKO/TrainingPeaks metrics | metadata only |
| R19 | not applicable (book chapter) | no statement | unknown | metadata only |
| R20 | no statement | no statement | unknown | abstract |
| R21 | no statement | no statement | unknown | abstract |
| R22 | no statement | no statement | unknown | abstract |
| R23 | no statement | no statement | unknown | abstract |
| R24 | no statement | no statement | unknown | abstract |
| R25 | no statement (author manuscript) | no statement | no | full-text methods |
| R26 | no statement | no statement | unknown | abstract |
| R27 | no statement | no statement | unknown | abstract |
| R28 | no statement | none declared | no | abstract |
| R29 | none (Europe PMC) | no statement | no | abstract |
| R30 | no statement | no statement | unknown | abstract |
| R31 | no statement | no statement | unknown | abstract |
| L1 | no statement | one author: funding from lighting and circadian-health companies, company co-founder | yes, indirect (lighting) | full text |

| ID | Source | Access | Use and limits |
| --- | --- | --- | --- |
| R1 | Foster et al. 2001, "A new approach to monitoring exercise training", J Strength Cond Res 15(1):109-115, PMID 11708692, DOI `10.1519/00124278-200102000-00019` | full-text methods (scanned author copy, OCR) | Session load = duration × global session RPE on a modified CR-10 scale, rated about 30 min after the bout. 12 cyclists and 14 basketball players vs summated HR zones; consistent but sRPE scores higher. Not interchangeable with HR-based load. |
| R2 | Foster et al. 2026, "Systematic Differences in Mean Rating of Perceived Exertion and Session Rating of Perceived Exertion During Training and Competition", IJSPP 21(11):1233-1237, PMID 42632634, DOI `10.1123/ijspp.2025-0209`, online 2026-08-22 | abstract (publisher 403) | 1,184 observations from one laboratory; global sRPE systematically above the mean of momentary ratings, mostly at ratings of 5 or more. No reconstruction from momentary RPE. Independent participant count unknown; mechanisms not adopted. |
| R3 | Poole et al. 2016, "Critical Power: An Important Fatigue Threshold in Exercise Physiology", Med Sci Sports Exerc 48(11):2320-2334, PMID 27031742, DOI `10.1249/MSS.0000000000000939` | abstract | Narrative review; hyperbolic power-duration model with CP and W′. Model foundation, not validation of our data preparation. |
| R4 | Karsten et al. 2015 (online 2014-09-27), "Validity and reliability of critical power field testing", Eur J Appl Physiol 115(1):197-204, PMID 25260244, DOI `10.1007/s00421-014-3001-z` | abstract | Field CP from 3/7/12-min efforts (single session with 30-min recovery, separate days, or training/race files) vs lab CP. Protocol-specific errors, not an individual confidence interval. Participant count not reached. |
| R5 | Lipková et al. 2025, "Field-based tests for determining critical speed among runners and its practical application: a systematic review", Front Sports Act Living 7:1520914, PMID 40134905, DOI `10.3389/fspor.2025.1520914` | full text | Runners only, 19 studies, 285 participants, no meta-analysis or pooled agreement. Recommends 2-3 trials of 3-12 min whose durations differ by at least 7 min; recovery is protocol-specific (30-60 min in included studies). |
| R6 | Quittmann & Piehl 2026, "The 3-min all-out test in cycling: a systematic review and meta-analysis on its reliability and validity", Eur J Appl Physiol 126(9):4673-4691, PMID 42479066, DOI `10.1007/s00421-026-06356-w`, online 2026-07-21 | full text | 20 studies, 284 participants, search to 2025-06-20. End-test power above CP (mean +11.7 W, limits of agreement -37.1 to +60.5 W); work above end power does not estimate W′ accurately. Possible publication bias. |
| R7 | Vesterinen et al. 2016, "Individual Endurance Training Prescription with Heart Rate Variability", Med Sci Sports Exerc 48(7):1347-1354, PMID 26909534, DOI `10.1249/MSS.0000000000000910` | full-text methods (author final draft) | 40 recreational runners, randomised. Morning 4-min supine RMSSD, 7-day rolling mean vs mean ± 0.5 SD. Within-group gains do not prove superiority. |
| R8 | Manresa-Rocamora et al. 2021, "Heart Rate Variability-Guided Training for Enhancing Cardiac-Vagal Modulation, Aerobic Fitness, and Endurance Performance", Int J Environ Res Public Health 18(19):10299, PMID 34639599, DOI `10.3390/ijerph181910299` | full text | 8 studies, 199 participants. Pooled endurance performance and VO2max effects not significant; the abstract's SMD 0.50 is the RMSSD/SD1 subgroup, overall vagal SMD 0.15. "Not significant" is not equivalence. |
| R9 | Schaffarczyk & Sperlich 2026, "Heart rate variability-guided endurance training: evaluating strengths, weaknesses, opportunities, and threats for load prescription and adjustment", Front Sports Act Living 8:1858271, PMID 42724227, DOI `10.3389/fspor.2026.1858271` | full text | Perspective without new data. HRV is non-specific; rolling baselines drift; no validated universal readiness formula. |
| R10 | Dial et al. 2025, "Validation of nocturnal resting heart rate and heart rate variability in consumer wearables", Physiol Rep 13(16):e70527, PMID 40834291, DOI `10.14814/phy2.70527` | full-text methods | 13 healthy adults, 536 nights vs Polar H10 ECG. Garmin Fenix 6 HRV only (150 nights): bias -1.84 ms, limits of agreement -15.2 to +11.6 ms, MAPE 10.5 %; Garmin resting HR excluded (no timestamp for its lowest window). Model- and protocol-specific. Industry letter (DOI `10.14814/phy2.70710`) responds; not a correction. |
| R11 | Catai et al. 2020 (online 2019-02-26), "Heart rate variability: are you using it properly? Standardisation checklist of procedures", Braz J Phys Ther 24(2):91-102, PMID 30852243, DOI `10.1016/j.bjpt.2019.02.006` | full text | Cardiology and rehabilitation context. Duration, position, breathing, time of day and artefact editing affect comparability; no numeric artefact threshold. |
| R12 | Walsh et al. 2021 (online 2020-11-03), "Sleep and the athlete: narrative review and 2021 expert consensus recommendations", Br J Sports Med 55(7):356-368, PMID 33144349, DOI `10.1136/bjsports-2020-102025` | full text (author version and supplement) | Sleep need is individual; a blanket 7-9 h target is unlikely to fit. Wearables overestimate duration and underestimate wake vs polysomnography; stages only where validated. |
| R13 | Phillips et al. 2017, "Irregular sleep/wake patterns are associated with poorer academic performance and delayed circadian and sleep/wake timing", Sci Rep 7:3216, PMID 28607474, DOI `10.1038/s41598-017-03171-4` | full-text methods | Introduces SRI: probability of the same sleep/wake state 24 h apart, 1-min epochs, naps included, rescaled to -100..100. 61 students analysed; not a validation study, no individual diagnosis. |
| R14 | Impellizzeri et al. 2021 (online 2020-12-17), "What Role Do Chronic Workloads Play in the Acute to Chronic Workload Ratio? Time to Dismiss ACWR and Its Underlying Theory", Sports Med 51(3):581-592, DOI `10.1007/s40279-020-01378-6` | abstract | ACWR rescales acute load and adds no predictive value in the reanalysed data. Not proof that load changes are irrelevant. |
| R15 | Ding et al. 2026, "Acute:chronic workload ratio and load management for team sports: a multilevel meta-analysis", Front Public Health 14:1896651, PMID 42662491, DOI `10.3389/fpubh.2026.1896651` | abstract | 16 studies, 797 athletes, g 0.35, I² 95.8 %, search to October 2024. No standalone prediction; team sport, not an endurance athlete. |
| R16 | Smyth & Muniz-Pumares 2020, "Calculation of Critical Speed from Raw Training Data in Recreational Marathon Runners", Med Sci Sports Exerc 52(12):2637-2645, PMID 32472926, DOI `10.1249/MSS.0000000000002412` | full-text methods | Passive CS from logged runs (best 400-5000 m efforts, linear distance-time fit). No lab validation; maximality unverified; D′ imprecise. Abstract and full text disagree on the runner count. |
| R17 | Morton, Fitz-Clarke & Banister 1990, "Modeling human performance in running", J Appl Physiol 69(3):1171-1177, PMID 2246166, DOI `10.1152/jappl.1990.69.3.1171` | abstract | Fitness-fatigue model with two exponentially decaying responses. No validation of our 42-/7-day parameters. |
| R18 | Allen, Coggan & McGregor 2019, *Training and Racing with a Power Meter*, 3rd ed., VeloPress, ISBN 978-1-937715-93-9 | metadata only (book not read) | Origin of NP, IF and TSS. Formula `TSS = s × NP × IF / (FTP × 3600) × 100` confirmed only in vendor text (V1); NP definition (30-s rolling mean, 4th power) not verified from the book. Not peer-reviewed; author interest. |
| R19 | Banister 1991, "Modeling elite athletic performance", in MacDougall, Wenger & Green (eds), *Physiological Testing of the High-Performance Athlete*, 2nd ed., Human Kinetics, pp. 403-424 or 403-425 (sources disagree), ISBN 0-87322-300-4 | metadata only | Average-HR TRIMP with HR reserve. Male weighting 0.64·e^(1.92·HRr) as cited elsewhere, not verified from the chapter; R25 prints 0.84 instead of the usual 0.86 for the female constant. |
| R20 | Sanders et al. 2017, "Methods of Monitoring Training Load and Their Relationships to Changes in Fitness and Performance in Competitive Road Cyclists", IJSPP 12(5):668-675, PMID 28095061, DOI `10.1123/ijspp.2016-0454` | abstract | 15 well-trained cyclists, 10 weeks. TSS vs change in power at 2 and 4 mmol/L: r = .75 and .79 (wide CIs); iTRIMP similar; luTRIMP strongest for the time trial. Group dose-response only, no agreement between methods. |
| R21 | van Erp et al. 2019, "The Influence of Exercise Intensity on the Association Between Kilojoules Spent and Various Training Loads in Professional Cycling", IJSPP 14(10):1395-1400, PMID 30958053, DOI `10.1123/ijspp.2018-0877` | abstract | 21 professionals, 11,716 sessions. Intensity changes the kJ-TSS relation but not kJ-sRPE or kJ-luTRIMP; TSS is not interchangeable with HR load. |
| R22 | Vermeire et al. 2021, "The Influence of Different Training Load Quantification Methods on the Fitness-Fatigue Model", IJSPP 16(9):1261-1269, PMID 33691278, DOI `10.1123/ijspp.2020-0662` | abstract | 9 participants, 8 weeks. Similar model error for Banister, Lucia and Edwards TRIMP, TSS and sRPE, but the load series evolve differently; "cannot be used interchangeably". |
| R23 | Vermeire et al. 2023, "Training Load and Acute Performance Decrements Following Different Training Sessions", IJSPP 18(3):284-292, PMID 36716743, DOI `10.1123/ijspp.2022-0157` | abstract | 11 recreational cyclists, 4 sessions. TSS and iTRIMP over-express intensity; only sRPE matched the acute performance drop. |
| R24 | Kesisoglou, Nicolò & Passfield 2021, "Cycling Performance and Training Load: Effects of Intensity and Duration", IJSPP 16(4):535-543, PMID 33059328, DOI `10.1123/ijspp.2020-0072` | abstract | 14 cyclists. Load metrics including TSS differed across bouts while the acute performance drop did not. |
| R25 | Kesisoglou et al. 2021, "Continuous Versus Intermittent Running: Acute Performance Decrement and Training Load", IJSPP 16(12):1794-1803, PMID 34021094, DOI `10.1123/ijspp.2020-0844` | full-text methods (author manuscript) | 11 runners (10 men). rTSS with threshold pace assumed at 88 % of 10-min speed; rTSS and the TRIMPs moved opposite to the performance drop. Evidence against, not a validation. |
| R26 | Wallace et al. 2014, "Establishing the criterion validity and reliability of common methods for quantifying training load", J Strength Cond Res 28(8):2330-2337, PMID 24662229, DOI `10.1519/JSC.0000000000000416` | abstract | 10 recreational athletes vs VO2. Test-retest CV: Banister TRIMP 15.6 %, Lucia TRIMP 10.7 %, sRPE 28.1 %. No TSS. |
| R27 | Klitzke Borszcz et al. 2019, "Is the Functional Threshold Power Interchangeable With the Maximal Lactate Steady State in Trained Cyclists?", IJSPP 14(8):1029-1035, PMID 30676826, DOI `10.1123/ijspp.2018-0572` | abstract | 15 cyclists. FTP vs MLSS bias 1.4 % ± 9.2 % (95 % limits of agreement). |
| R28 | Klitzke Borszcz et al. 2020, "Reliability of the Functional Threshold Power in Competitive Cyclists", Int J Sports Med 41(3):175-181, PMID 31952081, DOI `10.1055/a-1018-1965` | abstract | 25 cyclists; 20-min test CV 2.9 %, ICC 0.97. |
| R29 | Wong et al. 2022 (online 2023-02-20), "Functional threshold power is not a valid marker of the maximal metabolic steady state", J Sports Sci 40(23):2578-2584, PMID 36803419, DOI `10.1080/02640414.2023.2176045` | abstract | 13 cyclists; time to failure at FTP 33.7 ± 7.6 min. IF = 1 is not the heavy/severe boundary. |
| R30 | McGregor, Weese & Ratz 2009, "Performance modeling in an Olympic 1500-m finalist: a practical approach", J Strength Cond Res 23(9):2515-2523, PMID 19910822, DOI `10.1519/JSC.0b013e3181bf88be` | abstract | One elite runner, pace-based TSS. Use case, not a validation; no formula in the abstract. |
| R31 | Bossi et al. 2026, "Quantifying and Comparing Training Load Metrics in Cycling: A Methodology Review", Int J Sport Nutr Exerc Metab 36(5):588-598, PMID 42315095, DOI `10.1123/ijsnem.2026-0028` | abstract | Teaching review of how TSS, Edwards TRIMP and sRPE are computed and compared; no pooled agreement. |
| R32 | Coyle & González-Alonso 2001, "Cardiovascular drift during prolonged exercise: new perspectives", Exerc Sport Sci Rev 29(2):88-92, PMID 11337829, DOI `10.1097/00003677-200104000-00009` | abstract | Review. Stroke volume falls progressively after 10-20 min, mainly because HR rises. Mechanism for the warm-up exclusion, not a validated cut-off. |
| R33 | Hamilton et al. 1991, "Fluid replacement and glucose infusion during exercise prevent cardiovascular drift", J Appl Physiol 71(3):871-877, PMID 1757323, DOI `10.1152/jappl.1991.71.3.871` | abstract | 10 trained cyclists, 2 h at 70 % VO2max, 22 °C. HR +10 % from 20 to 120 min without fluid (2.9 % mass loss), +5 % with full replacement. Hydration confounds decoupling. |
| R34 | Wingo, Ganio & Cureton 2012, "Cardiovascular drift during heat stress: implications for exercise prescription", Exerc Sport Sci Rev 40(2):88-94, PMID 22410803, DOI `10.1097/JES.0b013e31824c43af` | abstract | Review. Drift starts about 10 min into moderate exercise; in heat the higher HR reflects a higher relative intensity. |
| R35 | Wingo, Stone & Ng 2020, "Cardiovascular Drift and Maximal Oxygen Uptake during Running and Cycling in the Heat", Med Sci Sports Exerc 52(9):1924-1932, PMID 32102057, DOI `10.1249/MSS.0000000000002324` | abstract | 7 men, 60 % VO2max at 35 °C: HR +19 % running, +17 % cycling between 15 and 45 min. Heat alone exceeds any decoupling band. |
| R36 | Maunder et al. 2021, "The Importance of 'Durability' in the Physiological Profiling of Endurance Athletes", Sports Med 51(8):1619-1628, PMID 33886100, DOI `10.1007/s40279-021-01459-0` | abstract | Narrative review; defines durability. Concept only, no decoupling formula or threshold. |
| R37 | Smyth et al. 2022, "Decoupling of Internal and External Workload During a Marathon", Sports Med 52(9):2283-2295, PMID 35511416, DOI `10.1007/s40279-022-01680-5` | abstract | 82,303 recreational marathon runners; a different ratio ((%HRmax)/(speed/CS), 35-40 km vs 5-10 km). Lower decoupling went with better performance. Observational; its bands do not transfer to Pa:HR. |
| R38 | Barsumyan et al. 2026, "The relationship between cadence decline, cardiovascular drift and aerobic decoupling as a marker of fatigue in well trained cyclists", BMC Sports Sci Med Rehabil 18(1):179, PMID 41923151, DOI `10.1186/s13102-026-01678-w` | full-text methods | 17 trained men, 60 min at 75 % FTP indoors with fan and fluid; Pw:HR 0-30 vs 31-60 min: 2.00 ± 2.38 %. No threshold. Convenience sample. |
| R39 | Barsumyan et al. 2025, "Quantifying training response in cycling based on cardiovascular drift using machine learning", Front Artif Intell 8:1623384, PMID 40687435, DOI `10.3389/frai.2025.1623384` | abstract | 20 athletes over 5 months; drift and Pw:HR decoupling strongly correlated. Not a reliability study; classifier not externally validated. |
| R40 | Cartón-Llorente, García-Pinillos & Jaén-Carrillo 2026, "Power-Based Running Durability in Trained Runners", Eur J Sport Sci 26(11):e70275, PMID 42897874, DOI `10.1002/ejsc.70275` | abstract | 12 trail runners, footpod power; adjusted for speed, running power did not drift. Background for runs with power. |
| R41 | Ettema & Lorås 2009, "Efficiency in cycling: a review", Eur J Appl Physiol 106(1):1-14, PMID 19229554, DOI `10.1007/s00421-009-1008-7` | abstract | Energy expenditure is linear in work rate; gross efficiency depends on work rate. A fixed kJ-to-kcal factor is an approximation. |
| R42 | Moseley & Jeukendrup 2001, "The reliability of cycling efficiency", Med Sci Sports Exerc 33(4):621-627, PMID 11283439, DOI `10.1097/00005768-200104000-00017` | abstract | 17 men: gross efficiency 19.8 ± 0.6 %, test-retest CV 4.2 %. Lab value, not a field constant. |
| R43 | Hopker et al. 2009, "The effects of training on gross efficiency in cycling: a review", Int J Sports Med 30(12):845-850, PMID 19941249, DOI `10.1055/s-0029-1237712` | abstract | Training can raise gross efficiency, so work-to-energy varies within an athlete. |
| R44 | Minetti et al. 2002, "Energy cost of walking and running at extreme uphill and downhill slopes", J Appl Physiol 93(3):1039-1046, PMID 12183501, DOI `10.1152/japplphysiol.01177.2001` | abstract | 10 elite mountain runners on a treadmill, slopes −0.45 to +0.45; cost of running as a polynomial of slope. Laboratory model, not Garmin's GAP; used for grade-adjusted speed (M8, pace at heart rate). |
| R45 | Sweet et al. 2004, "Quantitation of resistance training using the session rating of perceived exertion method", J Strength Cond Res 18(4):796-802, PMID 15574104, DOI `10.1519/14153.1` | abstract | Session RPE in resistance training rose with lifting intensity while total work fell; session RPE may underrate the mean of per-set ratings. Supports the AU of strength sessions, not a conversion into TSS. |
| R46 | Day et al. 2004, "Monitoring exercise intensity during resistance training using the session RPE scale", J Strength Cond Res 18(2):353-358, PMID 15142026, DOI `10.1519/R-13113.1` | abstract | Session RPE distinguished resistance-training intensities; ICC 0.88. No TSS conversion. |
| R47 | Plews et al. 2012, "Heart rate variability in elite triathletes, is variation in variability the key to effective training? A case comparison", Eur J Appl Physiol 112(11):3729-3741, PMID 22367011, DOI `10.1007/s00421-012-2354-4` | abstract | Two elite triathletes; the 7-day rolling mean of ln(RMSSD) and its CV followed training better than single days. Case comparison, morning recordings. |
| R48 | Plews et al. 2014, "Monitoring training with heart-rate variability: how much compliance is needed for valid assessment?", IJSPP 9(5):784-791, DOI `10.1123/IJSPP.2013-0455` | abstract | Trained triathletes; ln(RMSSD) averaged over 1-7 random days per week; standardised changes and correlations plateau after 3-4 days; recommends at least 3 valid days per week. |
| R49 | Buchheit 2014, "Monitoring training status with HR measures: do all roads lead to Rome?", Front Physiol 5:73, PMID 24578692, DOI `10.3389/fphys.2014.00073` | abstract | Review; recommends log-transformed vagal HRV indices and weekly means over single values; interpretation depends on context. |
| R50 | Mattioni Maturana et al. 2018, "Critical power: How different protocols and models affect its determination", J Sci Med Sport 21(7):742-747, PMID 29203319, DOI `10.1016/j.jsams.2017.11.015` | abstract | 13 trained cyclists, five exhaustive trials of about 1-20 min on separate days. CP was considerably overestimated when only trials under 10 min entered the fit, independent of the model; fits with two trials of 12-20 min agreed well with the criterion for CP and W′. Lab trials, not training files. |
| R51 | Hunter, Ledger & Muniz-Pumares 2023, "Remote determination of critical speed and critical power in recreational runners", IJSPP, PMID 37888148 | abstract | 23 recreational runners, 8 weeks of foot-pod training data vs time trials and 3-min all-out tests. CS/CP from habitual training agreed with the tests; D′/W′ agreed only weakly and were moderately reliable. Running, not cycling. |
| R52 | Manzi et al. 2009, "Relation between individualized training impulses and performance in distance runners", Med Sci Sports Exerc 41(11):2090-2096, PMID 19812506, DOI `10.1249/MSS.0b013e3181a6a959` | abstract (PubMed summary) | 8 recreational runners over 8 weeks: a training impulse weighted by each runner's own heart-rate and lactate profiles correlated with gains in speed at 2 and 4 mmol/L lactate and with 5 and 10 km performance; group-average weights did not. Small sample. Supports summing the impulse over the heart-rate distribution; the card keeps Banister weights. |
| R53 | Charoensap et al. 2025 (author order differs between sources), "Durability of the moderate-to-heavy intensity transition can be predicted using readily available markers of physiological decoupling", Eur J Appl Physiol 125:2911-2920, PMC12479576 | abstract | 51 trained cyclists pooled from four studies; power at VT1 before and after about 2.5 h of moderate cycling; HR decoupling correlated with the VT1 power loss (r = −0.76), respiratory frequency weaker, ventilation not. Candidate reference for M8; laboratory sessions, not field files. |
| R54 | Faude, Kindermann & Meyer 2009, "Lactate threshold concepts: how valid are they?", Sports Med 39(6):469-490, PMID 19453206, DOI `10.2165/00007256-200939060-00003` | abstract | Review of 25 lactate threshold concepts; the first rise of lactate above baseline (LT1) lies close to the first ventilatory threshold. Laboratory step tests; defines the target construct of M9, which does not measure it. |
| R55 | Seiler 2010, "What is best practice for training intensity and duration distribution in endurance athletes?", IJSPP 5(3):276-291, PMID 20861519, DOI `10.1123/ijspp.5.3.276` | abstract | Descriptive review; three-zone model with LT1/VT1 as the upper boundary of the easy zone. Background for M9, not a validation of field readings. |
| R56 | Rogers et al. 2021 (online 2021-01-15), "A New Detection Method Defining the Aerobic Threshold for Endurance Exercise and Training Prescription Based on Fractal Correlation Properties of Heart Rate Variability", Front Physiol 11:596567, PMID 33519504, DOI `10.3389/fphys.2020.596567` | full text | 17 men aged 19-52 (15 analysed), incremental treadmill run, ECG RR series, Kubios with smoothness-priors λ = 500, 2-minute windows recalculated every 5 s, box sizes 4-16. HR at DFA-α1 0.75 (154 bpm) against gas-exchange VT1 (152 bpm): r = 0.97, ICC 0.96. No women; the only artifacts were atrial premature beats; laboratory, not field files. |
| R57 | Gronwald, Rogers & Hoos 2020, "Fractal Correlation Properties of Heart Rate Variability: A New Biomarker for Intensity Distribution in Endurance Exercise and Training Prescription?", Front Physiol 11:550572, PMID 33071812, DOI `10.3389/fphys.2020.550572` | abstract | Perspective; DFA-α1 as a possible marker for intensity distribution from non-invasive wearables. Hypothesis, no new data. |
| R58 | Rogers & Gronwald 2022 (online 2022-05-09), "Fractal Correlation Properties of Heart Rate Variability as a Biomarker for Intensity Distribution and Training Prescription in Endurance Exercise: An Update", Front Physiol 13:879071, PMID 35615679, DOI `10.3389/fphys.2022.879071` | abstract | Narrative update by the same group: 0.75 as midpoint between correlated and uncorrelated behaviour, associated with the aerobic threshold in elite, recreational and cardiac populations; minimal bias at artifact levels below 3 %, negligible HRVT change at 6 %. Not an independent validation. |
| R59 | Gronwald & Hoos 2020 (online 2019-09-09), "Correlation properties of heart rate variability during endurance exercise: A systematic review", Ann Noninvasive Electrocardiol 25(1):e12697, PMID 31498541, DOI `10.1111/anec.12697` | abstract | 11 studies of acute dynamic endurance exercise; DFA-α1 distinguishes intensities, exercise durations and movement frequencies. Descriptive; no threshold agreement pooled. |
| R60 | Peng, Havlin, Stanley & Goldberger 1995, "Quantification of scaling exponents and crossover phenomena in nonstationary heartbeat time series", Chaos 5(1):82-87, PMID 11538314, DOI `10.1063/1.166141` | abstract | Introduces DFA for nonstationary heartbeat series with short- and long-range scaling exponents. Method origin; not an exercise study. |
| R61 | Tarvainen, Ranta-aho & Karjalainen 2002, "An advanced detrending method with application to HRV analysis", IEEE Trans Biomed Eng 49(2):172-175, PMID 12066885, DOI `10.1109/10.979357` | abstract | Smoothness-priors detrending acting as a time-varying high-pass filter before HRV analysis. Method origin; λ is a free parameter. |
| R62 | Schaffarczyk, Rogers, Reer & Gronwald 2022, "Validity of the Polar H10 Sensor for Heart Rate Variability Analysis during Resting State and Incremental Exercise in Recreational Men and Women", Sensors 22(17):6536, PMID 36081005, DOI `10.3390/s22176536` | abstract | 25 participants, cycling ramp. RR and heart rate: minimal bias against ECG; DFA-α1 shows significant bias and wider limits of agreement during exercise, up to -41 to +58 % at high intensity. One chest-strap model. |
| R63 | Keytel et al. 2005, "Prediction of energy expenditure from heart rate monitoring during submaximal exercise", J Sports Sci 23(3):289-297, PMID 15966347 | abstract | 115 regularly exercising adults aged 18-45, gas exchange; a model without VO2max explains 73 % of the variance (r = 0.857). Coefficients taken from secondary sources; fallback only. |
| R64 | Herrmann et al. 2024, "2024 Adult Compendium of Physical Activities: A third update of the energy costs of human activities", J Sport Health Sci 13(1):6-12, PMID 38242596 | abstract | Adult MET values; codes 02054 (resistance training, multiple exercises, 3.5 METs) and 02050 (vigorous, 6.0 METs). Population averages. |
| R65 | Joosen & Westerterp 2006, "Energy expenditure during overfeeding", Nutr Metab 3:25 | abstract | Thermic effect per macronutrient: protein 20-30 %, carbohydrate 5-15 %, fat 0-3 %. Checked against the abstract (L21 citation check). |
| R66 | LaForgia, Withers & Gore 2006, "Effects of exercise intensity and duration on the excess post-exercise oxygen consumption", J Sports Sci 24(12):1247-1264 | abstract | EPOC is about 6-15 % of the net exercise oxygen cost after continuous or intermittent exercise; weak evidence for a fixed share. |
| R67 | Byrne et al. 2005, "Metabolic equivalent: one size does not fit all", J Appl Physiol 99(3):1112-1119 | abstract | 1 MET (3.5 ml/kg/min) overestimates measured resting VO2 by about 35 %; supports correcting MET values to the measured resting rate. |
| R68 | Hall 2008, "What is the required energy deficit per unit weight loss?", Int J Obes 32(3):573-576 | abstract | Energy content of tissue change: 39.5 MJ/kg fat, 7.6 MJ/kg lean; the energy density of a weight change depends on body composition via Forbes' curve, so a fixed 7,700 kcal/kg misleads. Checked against the abstract (L21 citation check). |
| R69 | Jackson & Pollock 1978, "Generalized equations for predicting body density of men", Br J Nutr 40(3):497-504, PMID 14748950 | abstract | Samples of 308 and 95 men aged 18-61 against hydrostatic density; the 3-site (chest, abdomen, thigh) coefficients match a secondary reference. Generalized, not athlete-specific. |
| R70 | Jackson, Pollock & Ward 1980, "Generalized equations for predicting body density of women", Med Sci Sports Exerc 12(3):175-181 | metadata only | Women's 3-site (triceps, suprailiac, thigh) equation; coefficients match a secondary reference. Abstract not read. |
| R71 | Siri 1961, "Body composition from fluid spaces and density: analysis of methods", in Brozek & Henschel (eds), Techniques for Measuring Body Composition, National Academy of Sciences, pp. 223-244 (also cited as 223-234) | metadata only | Two-compartment conversion %fat = 495/D - 450; assumes constant fat and fat-free densities. Book chapter, reprint located, not read. |
| R72 | Cunningham 1980, "A reanalysis of the factors influencing basal metabolic rate in normal adults", Am J Clin Nutr 33(11):2372-2374, PMID 7435418 | full text (scanned copy) | 223 untrained adults from Harris & Benedict 1919, lean mass estimated from body-water equations; BMR = 501.6 + 21.6 LBM (adjusted R² 0.70, about 10 % individual error), abstract proposes 500 + 22 LBM. |
| R73 | Cunningham 1991, "Body composition as a determinant of energy expenditure: a synthetic review and a proposed general prediction equation", Am J Clin Nutr 54(6):963-969 | abstract (record) | General equation REE = 370 + 21.6 FFM, explaining 65-90 % of the variation; the formula known as Katch-McArdle. |
| R74 | American College of Sports Medicine, "ACSM's Guidelines for Exercise Testing and Prescription", metabolic equations | secondary sources | Walking: VO2 = 0.1 x S + 1.8 x S x G + 3.5 mL/kg/min (S in m/min, G as a fraction); the horizontal term is 0.1 mL O2/kg/m, valid for about 50-100 m/min. Reproduced identically by several secondary sources citing the 6th and 7th editions; the current edition's text was not checked. |
| R75 | Schmidt-Nielsen 1984, "Scaling: Why is animal size so important?", Cambridge University Press | secondary source (BioNumbers 110782) | Conventional energy equivalent of oxygen: 20.1 kJ per litre O2 for a mixed diet; it varies about 19.5-21.1 kJ/L with the fuel mix. |
| R76 | Rogers, Giles, Draper, Mourot & Gronwald 2021, "Detection of the Anaerobic Threshold in Endurance Sports: Validation of a New Method Using Correlation Properties of Heart Rate Variability", J Funct Morphol Kinesiol 6(2):38, DOI `10.3390/jfmk6020038` | abstract | 15 recreational male runners, Bruce treadmill protocol with 3-minute stages, ECG RR series. HR at DFA-α1 0.5 against gas-exchange VT2: bias −4 ± 10 bpm, limits of agreement −24 to +16 bpm. Treadmill, men only. |
| R77 | Van Hooren, Mennen, Gronwald, Bongers & Rogers 2025, "Correlation properties of heart rate variability to assess the first ventilatory threshold and fatigue in runners", J Sports Sci 43(2):125-134, DOI `10.1080/02640414.2023.2277034` | abstract | 14 runners, consumer chest belt, two incremental treadmill ramps. DFA-α1 0.75 close to VT1 when rested, with individual variability similar to gas-exchange methods; the relationship shifts with fatigue, so it holds only in a non-fatigued state. |
| R78 | Loucks, Kiens & Wright 2011, "Energy availability in athletes", J Sports Sci 29(Suppl 1):S7-S15, DOI `10.1080/02640414.2011.588958`, PMID 21793767 | abstract | Review: energy availability (intake less exercise energy expenditure) is a more useful concept than energy balance for athletes' diets; covers causes and effects of low availability. The abstract names no threshold; the 30 kcal/kg FFM line is not taken from it. |
| R79 | Mountjoy et al. 2023, "2023 International Olympic Committee's (IOC) consensus statement on Relative Energy Deficiency in Sport (REDs)", Br J Sports Med 57(17):1073-1097, DOI `10.1136/bjsports-2023-106994`, PMID 37752011 | abstract | Consensus: REDs are health and performance impairments in female and male athletes exposed to low energy availability, defined as too little intake relative to exercise energy expenditure. The abstract names no cut-off. |
| R80 | Garthe, Raastad, Refsnes, Koivisto & Sundgot-Borgen 2011, "Effect of two different weight-loss rates on body composition and strength and power-related performance in elite athletes", Int J Sport Nutr Exerc Metab 21(2):97-104, DOI `10.1123/ijsnem.21.2.97`, PMID 21558571 | abstract | 24 elite athletes with strength training, randomized to a target loss of 0.7 % (n = 13) or 1.4 % (n = 11) of body weight per week: lean mass rose about 2.1 % in the slow group and was unchanged in the fast group. |
| R81 | Hector & Phillips 2018, "Protein recommendations for weight loss in elite athletes: a focus on body composition and performance", Int J Sport Nutr Exerc Metab 28(2):170-177, DOI `10.1123/ijsnem.2017-0273`, PMID 29182451 | abstract | Narrative review: current recommendations for athletes losing weight are 1.6-2.4 g protein/kg/day. |
| R82 | Galbraith, Hopker, Lelliott, Diddams & Passfield 2014, "A single-visit field test of critical speed", IJSPP 9(6):931-935, PMID 24664950, DOI `10.1123/ijspp.2013-0507` | abstract (PubMed record) | 10 male distance runners; three outdoor-track runs of 3600, 2400 and 1200 m in one visit with 30 or 60 min recovery against treadmill runs at 100, 105 and 110 % of vVO2max. CS did not differ between tests (r = .89 and .82); D′ differed and did not correlate; typical error 0.14 m/s for CS and 88 m for D′; repeat variation 0.4 % (CS) and 13 % (D′). |
| R83 | Mishra et al. 2020, "Pre-symptomatic detection of COVID-19 from smartwatch data", Nat Biomed Eng 4(12):1208-1220, PMID 33208926, DOI `10.1038/s41551-020-00640-6` | abstract | Retrospective, 5262 smartwatch wearers, 32 with COVID-19; 26 (81 %) showed changes in heart rate, steps or sleep; a resting heart rate rule against the individual baseline flagged 63 % before symptom onset. |
| R84 | Natarajan, Su & Heneghan 2020, "Assessment of physiological signs associated with COVID-19 measured using wearable devices", npj Digit Med 3:156, DOI `10.1038/s41746-020-00363-7` | abstract | Fitbit users with confirmed or self-reported COVID-19: night breathing rate and heart rate rose and HRV fell around illness; physiological signs alone reached AUC 0.77 for illness on a given day. |
| R85 | Quer et al. 2021, "Wearable sensor data and self-reported symptoms for COVID-19 detection", Nat Med 27:73-77, DOI `10.1038/s41591-020-1123-x` | abstract | 30529 participants, 54 positive and 279 negative symptomatic cases; symptoms with resting heart rate, sleep and activity separated them with AUC 0.80. |
| R86 | Thomas, Erdman & Burke 2016, Position of the Academy of Nutrition and Dietetics, Dietitians of Canada, and the American College of Sports Medicine: "Nutrition and Athletic Performance", J Acad Nutr Diet 116(3):501-528, DOI `10.1016/j.jand.2015.12.006`, PMID 26920240 (also Med Sci Sports Exerc 48(3):543-568) | full text (Dietitians of Canada edition, Table 1) | Daily carbohydrate for fuel and recovery: light (low intensity or skill-based) 3-5 g/kg, moderate (about 1 h a day) 5-7 g/kg, high (endurance, 1-3 h a day moderate to high intensity) 6-10 g/kg, very high (more than 4-5 h a day) 8-12 g/kg; targets for days when training quality matters, adjusted to total energy needs. |
| R87 | Weidner, Cranston, Schurr & Kaminsky 1998, "The effect of exercise training on the severity and duration of a viral upper respiratory illness", Med Sci Sports Exerc 30(11):1578-1583, PMID 9813869, DOI `10.1097/00005768-199811000-00004` | abstract (Europe PMC record) | 34 moderately fit adults aged 18-29 trained 40 min every other day for 10 days at 70 % of heart-rate reserve after rhinovirus 16 inoculation, 16 controls did not; no difference in symptom scores or tissue weights. Small, young, healthy, one virus; says nothing about fever or systemic illness. |
| R88 | Schwellnus, Soligard, Alonso et al. 2016, "How much is too much? (Part 2) International Olympic Committee consensus statement on load in sport and risk of illness", Br J Sports Med 50(17):1043-1052, PMID 27535991, DOI `10.1136/bjsports-2016-096572` | full text (PMC open access; the abstract itself names neither fever nor return to training) | Consensus statement. Fever lowers heat regulation and fluid balance and so maximal oxygen uptake; performance can stay reduced 2-4 days after clinical recovery from an upper-respiratory illness; runners starting a race with systemic symptoms were 2-3 times less likely to finish. No number of symptom-free days found in the text read. |
| R89 | Ruuskanen, Luoto, Valtonen, Heinonen & Waris 2022, "Respiratory Viral Infections in Athletes: Many Unanswered Questions", Sports Med 52(9):2013-2021, PMID 35353361, DOI `10.1007/s40279-022-01660-9` | full text (Europe PMC XML) | Review. Fever is uncommon in athletes' respiratory infections; expert opinion advises rest from 1 day to 1 week after a febrile illness; the "neck-check rule" (exercise if symptoms are above the neck) lacks supporting evidence, may be hazardous and should be abandoned. No study of training or competing while ill; myocarditis risk exists. Supports rest with any symptom; the two-check-in count is a product rule. |
| R90 | Schoenfeld, Ogborn & Krieger 2017 (online 2016-07-19), "Dose-response relationship between weekly resistance training volume and increases in muscle mass: A systematic review and meta-analysis", J Sports Sci 35(11):1073-1082, PMID 27433992, DOI `10.1080/02640414.2016.1210197` | abstract | 15 studies (34 treatment groups); each additional weekly set per muscle group went with an effect-size increase of 0.023 (about 0.37 % more gain), and higher against lower weekly volume within studies differed by an effect size of 0.241 (about 3.9 %). The three-band comparison (under 5, 5-9, 10+ sets) only trended. Muscle-mass outcomes, not strength, sets counted per muscle group. Supports weekly sets as a dose measure (M15), not a target. |
| R91 | Baz-Valle, Balsalobre-Fernández, Alix-Fages & Santos-Concejero 2022, "A Systematic Review of The Effects of Different Resistance Training Volumes on Muscle Hypertrophy", J Hum Kinet 81:199-210, PMID 35291645, DOI `10.2478/hukin-2022-0017` | abstract | No difference between moderate and high volume for the quadriceps (p = 0.19) or biceps brachii (p = 0.59); high volume better for the triceps brachii (p = 0.01). Concludes 12-20 weekly sets per muscle group may be an optimum standard recommendation. Review of training studies; nothing about region groupings, Garmin categories or sets without a measured effort. Background for M15; no range is applied. |
| R92 | Guest, VanDusseldorp, Nelson et al. 2021 (online 2021-01-02), "International society of sports nutrition position stand: caffeine and exercise performance", J Int Soc Sports Nutr 18(1):1, PMID 33388079, DOI `10.1186/s12970-020-00383-4` | abstract (PubMed record) | Position stand: caffeine consistently improved exercise performance at 3-6 mg/kg body mass, the minimal effective dose may be as low as 2 mg/kg, very high doses (such as 9 mg/kg) bring more side effects without a need for them; 60 min before exercise is the most common timing (chewing gum may need less); aerobic endurance shows the most consistent moderate to large benefit. Says nothing in the abstract about late doses. Supports the 3 mg/kg dose 60 min before the start and the 6 mg/kg cap (M16). |
| R93 | Grgic, Grgic, Pickering, Schoenfeld, Bishop & Pedisic 2020 (online 2019-03-29), "Wake up and smell the coffee: caffeine supplementation and exercise performance - an umbrella review of 21 published meta-analyses", Br J Sports Med 54(11):681-688, PMID 30926628, DOI `10.1136/bjsports-2018-100278` | abstract (PubMed record) | Umbrella review of 21 meta-analyses: caffeine went with better aerobic endurance, strength, muscle endurance, power, jumping and speed; larger for aerobic than anaerobic exercise; evidence quality mostly moderate; some effects not clearly established once prediction intervals were considered; mostly young men studied. Supports that caffeine helps endurance performance; gives no dose or timing (M16). The issue text cites 53:681; the record says 54(11):681-688. |
| R94 | Spriet 2014, "Exercise and sport performance with low doses of caffeine", Sports Med 44 Suppl 2:S175-S184, PMID 25355191, DOI `10.1007/s40279-014-0257-8` | abstract (PubMed record) | Review: low doses (about 200 mg) can improve performance in some situations, with few side effects and probably through the central nervous system; the effect on short high-intensity sprints is unclear; responses are individual, so athletes may need to test about 200 mg before or during training and competition. The abstract does not name a late dose, 1-2 mg/kg or a time late in the event: the late dose, its timing and the 2 h threshold are the app's rule (M16). |
| R95 | EFSA Panel on Dietetic Products, Nutrition and Allergies (NDA) 2015, "Scientific Opinion on the safety of caffeine", EFSA Journal 13(5):4102, DOI `10.2903/j.efsa.2015.4102` | not read (publisher full text refused with 403; EFSA news item 2015-05-27 read) | Safety opinion. The limits used here (single doses up to 200 mg and up to 400 mg a day from all sources are no safety concern for healthy adults) are the athlete's decision text of 2026-12-05 (#4676) and were not checked against the full opinion. The news item notes concern about interrupted sleep and anxiety; the opinion's sleep timing figure was not read (M16). |
| L1 | Phillips & Steven 2026, "Perspective: sleep regularity—where do we go from here?", Sleep 49(8), PMID 42023690, DOI `10.1093/sleep/zsag114` | full text | Perspective without new data, formula, threshold or wearable/athlete content. Background only; not decision evidence. |

### Vendor documentation (not peer-reviewed)

| ID | Source | Access | Use and limits |
| --- | --- | --- | --- |
| V1 | TrainingPeaks articles: Friel 2009, https://www.trainingpeaks.com/learn/articles/estimating-training-stress-score-tss/ ; McGregor 2008 (updated 2026-04-13), https://www.trainingpeaks.com/learn/articles/running-training-stress-score-rtss-explained/ | full text (web) | TSS formula as text. The rTSS formula appears only as an image, so `hours × IF² × 100` for pace is unverified. |
| V2 | Intervals.icu forum, developer posts 2020-03-21 and 2020-03-26, https://forum.intervals.icu/t/hrss-normalized-trimp-training-load/569 | full text (web) | HRSS = normalised TRIMP, "100 = 1h max effort"; no formula, constants or peer-reviewed source. |
| V3 | Friel, TrainingPeaks, "Efficiency Factor and Decoupling" (2011-12-07, updated 2026-07-18), https://www.trainingpeaks.com/blog/efficiency-factor-and-decoupling/ | full text (web) | EF ride = NP / avg HR, run = normalized graded speed / avg HR; decoupling = (EF1 − EF2)/EF1 on a steady effort; "5 % or less" as a preference, no citations. |
| V4 | Friel, TrainingPeaks, "Aerobic Endurance and Decoupling" (2008-10-10, updated 2026-06-03), https://www.trainingpeaks.com/learn/articles/aerobic-endurance-and-decoupling/ | full text (web) | Bands < 5 %, 5-10 %, > 10 %, with "There's no hard research-based rule here"; heat and dehydration named as causes. |
| V6 | Garmin, "HRV Status" (health science page, https://www.garmin.co.jp/minisite/garmin-technology/health-science/hrv-status) and device manuals ("Daily RHR is calculated using the lowest 30 minute average in a 24 hour period", as quoted in Garmin forums) | search snippet only | HRV status = seven-night average of overnight HRV against a slowly adapting personal baseline after about three weeks; no formula. Resting HR definition as quoted, not verified from a manual page. |
| V5 | TrainingPeaks Help, "Aerobic Decoupling and Efficiency Factor" (204071724) and "Variability Index (VI)" (204071734) | search snippet only | VI = NP / AP; steady ride 1.00-1.02, MTB or cyclocross 1.13-1.50; decoupling under 20 min "not as valid". Not verified from the page. |

M8 search on 2026-11-07 (PubMed E-utilities, Crossref, vendor pages):
`aerobic decoupling`, `cardiovascular drift[ti] AND (2023:2026[dp])`,
`cardiac drift heat cycling`, `durability[ti] AND endurance AND (2024:2026[dp])`,
`efficiency factor[ti] AND heart rate`, `variability index AND normalized power`,
`gross efficiency cycling review`, author searches for R32-R43. Crossref
`filter=updates:<doi>` and PubMed `CommentsCorrections` found no correction or
retraction for R32-R43. No peer-reviewed validity or reliability study of EF or
VI and no peer-reviewed decoupling threshold was found.
R44 was added on 2026-11-07 (#1770) from a bibliographic search (PubMed
ID, repository records); its correction status was not checked.
R47 to R49 and V6 were added on 2026-11-07 (#1772) from a web search
(`Garmin HRV status 7-day average baseline`, `Plews 2014 compliance ln
rMSSD`, `Garmin resting heart rate lowest 30-minute average`) and the science
review's citations; their correction status was not checked.
R53 was added on 2026-11-08 (#1773) from a web search (`2025 European Journal
of Applied Physiology aerobic decoupling first ventilatory threshold
durability`); its correction status was not checked.
R50 and R51 were added on 2026-11-08 (#1773) from a web search
(`Mattioni Maturana 2018 critical power trial duration`, `Hunter 2023 critical
power W' training data`) and the science review's citations; their correction
status was not checked.
R45 and R46 were added on 2026-11-07 (#1771) from a web and PubMed search
(`session RPE resistance training`, TrainingPeaks and Intervals.icu pages on
TSS from RPE); no study converting session-RPE AU into TSS was found. Their
correction status was not checked.
R54 and R55 were added on 2026-11-12 (#2427) from a web search (`heart rate
drift test aerobic threshold validity`, `Firstbeat aerobic threshold heart rate
speed`, `intervals.icu DFA a1 aerobic threshold`) and the method document on
the issue; no peer-reviewed validation of a decoupling or drift test against a
laboratory LT1 was found. Their correction status was not checked.
R56 to R62 were added on 2026-11-13 (#2131) for M10 from bibliographic
records (Crossref, Europe PMC); R56 was read in full text (methods, limits),
the others by abstract. Searches: `DFA alpha1 first ventilatory threshold`,
`Rogers Gronwald fractal correlation properties heart rate variability`,
`smoothness priors detrending HRV`. Crossref `filter=updates:<doi>` found no
correction or retraction for R56 to R62. No independent field validation of a
DFA-α1 threshold from uncontrolled outdoor sessions and no study of optical
heart-rate RR was found in this targeted search.
R76 and R77 were added on 2026-11-21 (#3833) for the M10 running step test
from bibliographic records (Crossref, publisher abstracts); their correction
status was not checked. No study comparing stage lengths of a running step
test for DFA-α1 was found.
R82 was added on 2026-11-22 (#3919) from a PubMed record (E-utilities); its
correction status was not checked.
R87 to R89 were added on 2026-11-22 (#3919) for the M14 symptom rule from
Europe PMC records and PMC full text; their correction status was not checked.
Myocarditis animal studies and post-Covid return-to-play guidance were not
verified and are not registered.
R90 and R91 were added on 2026-12-05 (#4589) for M15 from PubMed records
(E-utilities, abstracts only); their correction status was not checked.
R92 to R94 were added on 2026-12-06 (#4676) for M16 from PubMed records
(E-utilities, abstracts only); R95 from the athlete's decision text and an EFSA
news item, the opinion itself was not readable; their correction status was
not checked.
R52 was added on 2026-11-08 (#1773) from a PubMed search
(`Manzi individualized training impulse`); its correction status was not
checked.

M6 search on 2026-11-06 (PubMed E-utilities, Europe PMC, publisher and vendor
pages): `"training stress score"[tiab] AND 2020:2026[dp]`,
`"normalized power"[tiab] AND (cycling OR cyclists) AND 2018:2026[dp]`,
`functional threshold power validity cyclists`, `hrTSS[tiab]`, `rTSS[tiab]`,
`"running power" AND (training load OR stress score)`, internal vs external
load in endurance athletes 2023-2026, and systematic reviews of training load
2023-2026. Crossref `filter=updates:<doi>` and PubMed `CommentsCorrections`
found no correction or retraction for R20-R31. No 2023-2026 systematic review
on internal vs external load agreement in endurance athletes was found.

### Newer work found, not yet decision evidence

- Czeisler et al. 2026, Sleep, DOI `10.1093/sleep/zsaf299` (abstract): two
  open-source SRI calculators gave substantially different scores. An SRI
  implementation must name its exact calculator and settings.
- Dai et al. 2025, BMC Sports Sci Med Rehabil, DOI
  `10.1186/s13102-025-01247-7` (abstract): sRPE and HR load agree much less
  for functional and strength sessions than for ergometer rowing.
- Anderson et al. 2026, Sports Med, DOI `10.1007/s40279-026-02410-x`
  (abstract): scoping review of CS and D′; protocol choice changes both.
