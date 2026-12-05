// The estimates of a window per sport (#4518) and the offers of a new LT1 or LT2 (#4135).
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions } = require("./frontend-harness.cjs");

const NAMES = ["zoneValueText", "thresholdMainText", "LT2_VALUE_LABELS", "lt2Duration", "lt2AdoptValues", "lt2RangeText", "THRESHOLD_ROW_NAMES", "THRESHOLD_STEADY_NAMES", "THRESHOLD_SESSION_NOUNS", "THRESHOLD_LOCAL_METHODS", "thresholdProviderName","thresholdSpan", "thresholdRowBasis", "thresholdRowValues", "thresholdEstimateRow"];
const plain = (value) => JSON.parse(JSON.stringify(value));

const ESTIMATES = {
  run: {
    dfa_alpha1: { status: "ok", heart_rate_bpm: 169, pace_seconds_per_km: 256, sessions: 6, window_days: 60, quality: "good" },
    critical_speed: { status: "unknown", reason: "Keine unabhängigen 3, 7, 12-Minuten-Belastungen in 42 Tagen.", sessions: 0 },
  },
  ride: {
    dfa_alpha1: { status: "unknown", reason: "nur aus Läufen", sessions: 0 },
    critical_power: { status: "ok", power_w: 271, durations_s: [180, 420, 720, 1200], window_days: 42, quality: "low" },
  },
};

function estimates(globals = {}) {
  return extractFunctions("settings.js", NAMES, {
    state: { data: {} },
    formatPace: (seconds) => `${Math.floor(seconds / 60)}:${String(Math.round(seconds % 60)).padStart(2, "0")} /km`,
    AppFormat: require("../public/format.js"),
    // shared.js's day with its year, as the page shows it.
    dateLabel: (iso) => iso.split("-").reverse().join("."),
    ...globals,
  });
}

// Rows as GET /api/thresholds/estimates answers them.
const row = (fields) => ({ status: "ok", reason: null, values: {}, sessions: null, from: null, to: null, quality: null, spread_pct: null, in_effect: false, adopt: [], ...fields });
const DFA_LT2 = row({
  method: "dfa_alpha1", values: { heart_rate_bpm: 169, pace_seconds_per_km: 256 }, sessions: 6, from: "2026-10-18", to: "2026-11-30", quality: "good", spread_pct: 2.1, in_effect: true,
  range: { heart_rate_bpm: [-24, 16] },
  adopt: [{ sport: "run", source: "dfa_alpha1", value: "heart_rate", shown: 169, window_weeks: 8 }, { sport: "run", source: "dfa_alpha1", value: "pace", shown: 256, window_weeks: 8 }],
});
const CRITICAL_SPEED = row({ method: "critical_speed", values: { pace_seconds_per_km: 249 }, from: "2026-10-12", to: "2026-12-01", quality: "low", durations_s: [180, 360, 720], adopt: [{ sport: "run", source: "critical_speed", value: "pace", shown: 249, window_weeks: 8 }] });
const GARMIN = row({ method: "garmin", values: { heart_rate_bpm: 171, pace_seconds_per_km: 258 }, to: "2026-11-28" });
const STEP_LT1 = row({ method: "step_test", values: { heart_rate_bpm: 145, pace_seconds_per_km: 312 }, sessions: 1, from: "2026-11-21", to: "2026-11-21", quality: "good", adopt: [{ step_test: "act_1", heart_rate_bpm: 145 }] });
const STEP_UNKNOWN = row({ method: "step_test", status: "unknown", reason: "nicht erreicht", sessions: 1, from: "2026-11-21", to: "2026-11-21" });
const STEADY_RUN = row({ method: "steady_sessions", values: { pace_seconds_per_km: 320 }, sessions: 5, from: "2026-10-14", to: "2026-12-02" });
const STEADY_RIDE = row({ method: "steady_sessions", values: { power_w: 190 }, sessions: 4, from: "2026-10-20", to: "2026-12-01" });
const DFA_LT1 = row({ method: "dfa_alpha1", values: { heart_rate_bpm: 142 }, sessions: 1, from: "2026-10-10", to: "2026-12-03", quality: "good", adopt: [{ percent_lthr: 88, window_weeks: 12 }] });

test("a run's LT2 rows read as method, quality, value in effect, values and basis (#4518)", () => {
  const { thresholdEstimateRow } = estimates();
  const dfa = plain(thresholdEstimateRow("run", "lt2", DFA_LT2));
  assert.deepEqual([dfa.name, dfa.quality, dfa.inEffect, dfa.values, dfa.basis], ["DFA-α1 0,5", "good", true, "169 bpm (−24/+16) · 4:16 /km", "6 harte Läufe · 18.10.–30.11."]);
  // Its receipt names the method as the approved receipt does: "DFA-α1: LT2 …".
  assert.equal(dfa.receiptName, "DFA-α1");
  // F8: pulse and pace are adoptable one by one, from the server's bodies, with the window they were shown for.
  assert.deepEqual(dfa.adopt.map((item) => [item.value, item.shown, item.label]), [["heart_rate", 169, "Herzfrequenz 169 bpm"], ["pace", 256, "Pace 4:16 /km"]]);
  assert.deepEqual([dfa.window_weeks, dfa.activity_id, dfa.source], [8, null, "dfa_alpha1"]);
  const critical = plain(thresholdEstimateRow("run", "lt2", CRITICAL_SPEED));
  assert.deepEqual([critical.name, critical.quality, critical.values, critical.basis], ["Kritische Geschwindigkeit (CS)", "low", "4:09 /km", "Bestwerte 3, 6 und 12 min · 12.10.–01.12. · meist einige Prozent über der Dauerschwelle"]);
  const garmin = plain(thresholdEstimateRow("run", "lt2", GARMIN));
  assert.deepEqual([garmin.name, garmin.values, garmin.basis, garmin.adopt], ["Garmin", "171 bpm · 4:18 /km", "vom 28.11.2026", []]);
});

test("LT1 rows: the DFA-α1 row keeps its request body, the step test names its test, the steady sessions adopt nothing (#4518)", () => {
  const { thresholdEstimateRow } = estimates();
  const dfa = plain(thresholdEstimateRow("run", "lt1", DFA_LT1));
  assert.deepEqual([dfa.name, dfa.values, dfa.basis, dfa.window_weeks], ["DFA-α1 0,75", "142 bpm", "1 Lauf · 10.10.–03.12.", 12]);
  assert.deepEqual(dfa.adopt, [{ percent_lthr: 88, window_weeks: 12 }]);
  const step = plain(thresholdEstimateRow("run", "lt1", STEP_LT1));
  assert.deepEqual([step.name, step.values, step.basis], ["Stufentest", "145 bpm · 5:12 /km", "1 Test · 21.11."]);
  assert.deepEqual(step.adopt, [{ step_test: "act_1", heart_rate_bpm: 145 }]);
  const steady = plain(thresholdEstimateRow("run", "lt1", STEADY_RUN));
  assert.deepEqual([steady.name, steady.values, steady.basis, steady.adopt], ["Lockere Läufe am LT1-Puls", "5:20 /km", "5 Läufe · 14.10.–02.12.", []]);
  const ride = plain(thresholdEstimateRow("ride", "lt1", STEADY_RIDE));
  assert.deepEqual([ride.name, ride.values, ride.basis], ["Lockere Fahrten am LT1-Puls", "190 W", "4 Fahrten · 20.10.–01.12."]);
});

test("an unknown row shows its reason and offers nothing; a step test names its own day alone", () => {
  const { thresholdEstimateRow, thresholdSpan } = estimates();
  const unknown = plain(thresholdEstimateRow("run", "lt2", STEP_UNKNOWN));
  assert.deepEqual([unknown.unknown, unknown.values, unknown.basis, unknown.adopt], [true, "unbekannt", "nicht erreicht", []]);
  assert.equal(thresholdSpan("2026-11-21", "2026-11-21"), "21.11.");
  assert.equal(thresholdSpan("2026-10-10", "2026-12-03"), "10.10.–03.12.");
  assert.equal(thresholdSpan(null, null), "");
});

test("the DFA-α1 heart rate shows its cited limits of agreement, other values none (#3920 C7)", () => {
  const { thresholdRowValues, lt2RangeText } = estimates();
  assert.equal(thresholdRowValues(DFA_LT2), "169 bpm (−24/+16) · 4:16 /km");
  assert.equal(thresholdRowValues({ ...DFA_LT2, range: undefined }), "169 bpm · 4:16 /km");
  assert.equal(thresholdRowValues(STEADY_RIDE), "190 W");
  assert.equal(lt2RangeText({ value: "heart_rate" }, { range: { heart_rate_bpm: [-5, 0] } }), " (−5/+0)");
});

test("an estimate's adoptable values keep their order and labels, as the calendar's step test adopts them", () => {
  const { lt2AdoptValues } = estimates();
  assert.deepEqual(plain(lt2AdoptValues("dfa_alpha1", ESTIMATES.run.dfa_alpha1)).map((item) => [item.value, item.shown, item.label]), [["heart_rate", 169, "Herzfrequenz 169 bpm"], ["pace", 256, "Pace 4:16 /km"]]);
  assert.deepEqual(plain(lt2AdoptValues("critical_power", ESTIMATES.ride.critical_power)).map((item) => item.label), ["Leistung 271 W"]);
  assert.deepEqual(plain(lt2AdoptValues("critical_speed", ESTIMATES.run.critical_speed)), []);
});

// #4135: the offers as PR 1's profile read returns them.
const OFFER_LT2 = { key: "lt2:run:heart_rate:dfa_alpha1:172", threshold: "lt2", sport: "run", metric: "heart_rate", source: "dfa_alpha1", value: 172, unit: "bpm", current: 168, sessions: 4, window_days: 60, quality: "good", spread_pct: 2.1, newest: "2026-11-21", adopt: { sport: "run", source: "dfa_alpha1", value: "heart_rate", shown: 172 } };
const OFFER_LT1 = { ...OFFER_LT2, key: "lt1:run:heart_rate:dfa_alpha1:151", threshold: "lt1", value: 151, current: 148, sessions: 6, spread_pct: 3.4, adopt: { percent_lthr: 88 } };
const OFFER_CS = { ...OFFER_LT2, key: "lt2:run:pace:critical_speed:242", metric: "pace", source: "critical_speed", value: 242, unit: "s/km", current: 245, sessions: null, window_days: 42, spread_pct: null };
const OFFER_GARMIN = { ...OFFER_LT2, key: "lt2:ride:power:garmin:270", sport: "ride", metric: "power", source: "garmin", value: 270, unit: "W", current: null, sessions: null, window_days: null, quality: null, spread_pct: null, newest: "2026-11-19" };

function offers() {
  return extractFunctions("settings.js", ["THRESHOLD_OFFER_SOURCES", "THRESHOLD_OFFER_DFA", "THRESHOLD_OFFER_UNITS", "thresholdOfferNumber", "thresholdOfferBasis", "dismissedThresholdOffers", "thresholdOffersFor", "thresholdOfferView", "thresholdOfferWhen"], { state: { data: {} }, AppFormat: require("../public/format.js") });
}

test("an offer card names the value, the value in effect, source, basis and quality (#4135)", () => {
  const { thresholdOfferView } = offers();
  const lt2Offer = plain(thresholdOfferView(OFFER_LT2));
  assert.deepEqual([lt2Offer.title, lt2Offer.when, lt2Offer.value, lt2Offer.before], ["Neue LT2", "nach dem Lauf am 21.11.", "172 bpm", "bisher 168"]);
  assert.deepEqual(lt2Offer.facts, [["Quelle", "DFA-α1 0,5 · Brustgurt"], ["Basis", "4 harte Läufe in 60 Tagen"], ["Qualität", "gut · Spanne 2,1 %"]]);
  assert.equal(lt2Offer.detail, "bisher 168 · DFA-α1 0,5 · 4 harte Läufe in 60 Tagen · gut");
  assert.equal(lt2Offer.brief, "bisher 168 · DFA-α1 · 4 Läufe");
  const lt1Offer = plain(thresholdOfferView(OFFER_LT1));
  assert.deepEqual([lt1Offer.title, lt1Offer.value, lt1Offer.before], ["Neue LT1", "151 bpm", "bisher 148"]);
  assert.deepEqual(lt1Offer.facts, [["Quelle", "DFA-α1 0,75 · Brustgurt"], ["Basis", "6 Läufe in 60 Tagen"], ["Qualität", "gut · Spanne 3,4 %"]]);
});

test("CS shows the pace as m:ss, and Garmin has neither basis nor quality (#4135)", () => {
  const { thresholdOfferView } = offers();
  const cs = plain(thresholdOfferView(OFFER_CS));
  assert.deepEqual([cs.value, cs.before], ["4:02 /km", "bisher 4:05"]);
  assert.deepEqual(cs.facts, [["Quelle", "CS"], ["Basis", "Bestwerte in 42 Tagen"], ["Qualität", "gut"]]);
  assert.equal(cs.brief, "bisher 4:05 · CS");
  const garmin = plain(thresholdOfferView(OFFER_GARMIN));
  assert.deepEqual([garmin.value, garmin.before, garmin.when], ["270 W", null, "vom 19.11."]);
  assert.deepEqual(garmin.facts, [["Quelle", "Garmin"]]);
  assert.equal(garmin.detail, "Garmin");
});

test("a sport's offers are its own; none or a failed read is no offer (#4135)", () => {
  const { thresholdOffersFor, thresholdOfferWhen } = offers();
  const all = [OFFER_LT2, OFFER_GARMIN];
  assert.deepEqual(plain(thresholdOffersFor("run", all)).map((offer) => offer.key), [OFFER_LT2.key]);
  assert.deepEqual(plain(thresholdOffersFor("ride", all)).map((offer) => offer.key), [OFFER_GARMIN.key]);
  assert.deepEqual(plain(thresholdOffersFor("run", null)), []);
  assert.equal(thresholdOfferWhen({ ...OFFER_LT2, sport: "ride", source: "critical_power" }), "nach der Fahrt am 21.11.");
  assert.equal(thresholdOfferWhen({ ...OFFER_LT2, newest: null }), "");
});

test("Analyse lists each known local estimate as an estimate", () => {
  const { withLt2Estimates } = extractFunctions("performance-view.js", ["withLt2Estimates"]);
  const values = plain(withLt2Estimates({}, ESTIMATES));
  assert.deepEqual(values.run_lt2_dfa_hr_bpm, { value: 169, unit: "bpm", estimated: true });
  assert.deepEqual(values.cycling_lt2_cp_watts, { value: 271, unit: "W", estimated: true });
  assert.equal(values.run_lt2_cs_pace_seconds_per_km, undefined);
  assert.deepEqual(plain(withLt2Estimates({ a: 1 }, null)), { a: 1 });
});
