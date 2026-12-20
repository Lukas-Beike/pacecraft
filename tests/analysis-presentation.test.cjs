const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, FakeElement, fakeDocument, textOf } = require("./frontend-harness.cjs");

test("h() applies a style object to the element's own style instead of replacing it (#3596)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const node = h("span", { className: "mark", style: { left: "40%", width: "10%" } });
  // A browser drops an object assigned to `style`; the element's own style must carry the values.
  assert.equal(typeof node.style.setProperty, "function", "the element's own style object stays");
  assert.deepEqual([node.style.left, node.style.width], ["40%", "10%"]);
  // A style text still sets the attribute as before.
  assert.equal(h("span", { style: "color: red" }).style, "color: red");
});

test("an explanation opens in place under its button and closes again (A-08)", () => {
  const { bindAnalysisPopover } = extractFunctions(["body-charts.js", "energy.js"], ["bindAnalysisPopover"]);
  const listeners = { button: {}, info: {} };
  const attrs = {};
  const button = { removeAttribute() {}, setAttribute: (name, value) => { attrs[name] = value; }, addEventListener: (type, handler) => { listeners.button[type] = handler; }, focus() {} };
  const info = { id: "info-1", hidden: false, removeAttribute() {}, setAttribute() {}, addEventListener: (type, handler) => { listeners.info[type] = handler; } };
  bindAnalysisPopover(button, info);
  assert.deepEqual([info.hidden, attrs["aria-expanded"], attrs["aria-controls"]], [true, "false", "info-1"]);
  listeners.button.click();
  assert.deepEqual([info.hidden, attrs["aria-expanded"]], [false, "true"]);
  listeners.info.keydown({ key: "Escape" });
  assert.deepEqual([info.hidden, attrs["aria-expanded"]], [true, "false"]);
});
test("ratio units such as W/bpm keep significant digits and small efficiencies are not rounded to zero", () => {
  const { analysisValue } = extractFunctions(["body-charts.js", "energy.js"], ["analysisRatioUnit", "analysisCountUnit", "analysisNumber", "analysisValue"], { AppFormat: require("../public/format.js") });
  assert.equal(analysisValue(0.0234, "(m/s)/bpm"), "0,0234 (m/s)/bpm");
  assert.equal(analysisValue(1.4237, "W/bpm"), "1,42 W/bpm");
  assert.equal(analysisValue(1.5, "W/bpm"), "1,5 W/bpm");
  assert.equal(analysisValue(12.34, "W"), "12,3 W", "other units keep one decimal");
  assert.equal(analysisValue(10.123456789, ""), "10,1");
  // Hours read as h:mm; a negative value that rounds to 0:00 carries no sign (#3933).
  assert.equal(analysisValue(-0.5, "h"), "−30 min");
  assert.equal(analysisValue(-0.004, "h"), "0 min");
  // A precise VO2max keeps its decimal; a whole value stays whole (#2263).
  assert.equal(analysisValue(54.3, "ml/kg/min"), "54,3 ml/kg/min");
  assert.equal(analysisValue(54, "ml/kg/min"), "54 ml/kg/min");
  assert.equal(analysisValue(null, "W/bpm"), "unbekannt");
});

test("analysisHasData is true only when a series holds a valid finite point", () => {
  const { analysisValidPoint, analysisHasData } = extractFunctions(["body-charts.js", "energy.js"], ["analysisValidPoint", "analysisHasData"]);
  const has = (...seriesPoints) => analysisHasData(seriesPoints.map((points) => ({ points })));
  assert.equal(has(), false, "no series at all");
  assert.equal(has([]), false, "a series without points");
  assert.equal(has([{ date: "2026-10-10", value: null }, { date: "2026-10-11", value: "x" }]), false, "only invalid points");
  assert.equal(has([{ date: "2026-10-10", value: null }], [{ date: "2026-10-11", value: 0 }]), true, "partially filled: a zero is a valid measurement");
  assert.equal(has([{ date: "2026-10-10", value: 3.1 }, { date: "2026-10-11", value: 3.4 }]), true, "filled");
  assert.equal(analysisValidPoint({ value: Infinity }), false);
});

const BODY_OVERVIEW_FUNCTIONS = ["bodySourceShown", "bodyOverviewLatest", "bodyFoldFat", "bodyLeanMass", "bodyOverviewReading", "WATER_HINT_CAUSES", "waterHintText", "BODY_COMPOSITION_ROWS", "bodyOverviewRow", "skinfoldSumRow", "energyGoalText", "energyGoalRow", "mealCountText", "mealCountRow", "mealDraftsRow", "renderBodyAnalysis"];

function bodyOverviewHarness(root, reads, profile = { body_fat_pct: "18.5" }) {
  return extractFunctions(["body-charts.js", "energy.js"], BODY_OVERVIEW_FUNCTIONS, {
    state: { data: { profile } }, document: { ...fakeDocument(), getElementById: () => root },
    ENERGY_GOAL_NAMES: { lose: "Abnehmen", hold: "Halten", build: "Aufbauen" }, openEnergyGoalDialog: () => {}, openMealCountDialog: () => {},
    isPreferredSource: (item, preferred) => item.source_provider === preferred,
    analysisValidPoint: (p) => p.value != null, dateLabel: (v) => v, analysisValue: (v, unit) => `${v} ${unit}`,
    bodyEntryPreview: {}, analysisPeriodControls: () => new FakeElement("nav"), bodyHistoryPeriod: "91d", bodyMetricChart: () => null,
    analysisPeriod: (key) => ({ key }), trendHistoryFor: () => null, BASE_PERIOD_DAYS: 91,
    energyBodyCards: () => [], loadEnergy: (day) => (reads.loaded ||= []).push(day), loadSkinfolds: () => {}, openBodyFatDialog: () => {}, openWeightDialog: () => {},
    bodyEditButton: (label) => Object.assign(new FakeElement("button"), { label }),
    bodyRetryButton: () => Object.assign(new FakeElement("button"), { label: "Erneut laden" }),
    get skinfoldRead() { return reads.skinfolds; },
    get energyRead() { return reads.energy ?? null; },
  });
}

test("meals per day: training and rest day, a snack in the singular (#5010)", () => {
  const { mealCountText } = bodyOverviewHarness(new FakeElement("div"), {});
  assert.equal(mealCountText({ meals_training: "3", snacks_training: "2", meals_rest: "3", snacks_rest: "1" }), "Training 3 + 2 Snacks · Ruhe 3 + 1 Snack");
  assert.equal(mealCountText({ meals_rest: "4", snacks_rest: "0" }), "Ruhe 4");
  assert.equal(mealCountText({ snacks_training: "2" }), "Training – + 2 Snacks");
  assert.equal(mealCountText({}), "nicht gesetzt");
});

test("Mahlzeitenvorschläge stand on until the profile says off (#5085)", () => {
  const row = (profile) => bodyOverviewHarness(new FakeElement("div"), {}, profile).mealDraftsRow();
  const chip = (profile) => row(profile).children[1].children[0];
  assert.equal(textOf(row({}).children[0]), "Mahlzeitenvorschläge");
  assert.deepEqual([chip({}).children[0].checked, textOf(chip({}).children[1])], [true, "An"]);
  assert.deepEqual([chip({ meal_drafts: "off" }).children[0].checked, textOf(chip({ meal_drafts: "off" }).children[1])], [false, "Aus"]);
});

test("body overview: the newest own body fat with its source, weight with its source, lean mass derived (#3402)", () => {
  const root = Object.assign(new FakeElement("div"), { querySelectorAll: () => [] });
  const reads = { skinfolds: { measurements: [{ date: "2026-11-10", body_fat_pct: 13.9 }] } };
  const { renderBodyAnalysis, bodyFoldFat } = bodyOverviewHarness(root, reads);
  const series = (provider, source, points) => ({ source_provider: provider, source, points: points.map(([date, value]) => ({ date, value })) });
  const body = (fat) => ({ preferred_providers: { weight_kg: "garmin", body_fat_pct: "garmin" }, windows: { "12w": { start: "2026-10-01", end: "2026-11-17", metrics: {
    weight_kg: [series("garmin", "Garmin Connect", [["2026-11-16", 80]])],
    body_fat_pct: [series("garmin", "Garmin Connect", [["2026-11-17", 22]]), series(null, "Lokal", fat)],
  } } } });
  const rows = (fat) => { renderBodyAnalysis(body(fat)); return root.children[0].children[0].children[1].children; };
  // An entered percentage newer than the folds is the KFA; the scale's newer 22 % is not KFA (#3336).
  let shown = rows([["2026-11-15", 15]]);
  assert.equal(textOf(shown[0].children[0]), "GewichtGarmin Connect · 2026-11-16");
  assert.equal(textOf(shown[1].children[0]), "KörperfettEingetragen · 2026-11-15");
  assert.equal(textOf(shown[1].children[1]), "15 %");
  assert.equal(shown[0].children[2].children[0].label, "Gewicht eintragen");
  assert.equal(shown[1].children[2].children[0].label, "Körperfett eintragen");
  // #4047: the server's water hint stands under the weight's source line, only for the shown weigh-in and with no figure.
  const hintText = () => textOf(rows([["2026-11-15", 15]])[0].children[0]);
  reads.energy = { water_hint: { date: "2026-11-16", direction: "up", causes: ["salt", "carbs"] } };
  assert.equal(hintText(), "GewichtGarmin Connect · 2026-11-16Wahrscheinlich Wasser: gestern viel Salz und Kohlenhydrate");
  reads.energy = { water_hint: { date: "2026-11-16", direction: "up", causes: ["carbs"] } };
  assert.match(hintText(), /Wahrscheinlich Wasser: gestern viele Kohlenhydrate$/);
  reads.energy = { water_hint: { date: "2026-11-16", direction: "down", causes: ["carbs_after_session"] } };
  assert.match(hintText(), /Wahrscheinlich Wasser: gestern wenig Kohlenhydrate nach langer Einheit$/);
  // #4913: loading water around a race is named and left out of the trend.
  reads.energy = { water_hint: { date: "2026-11-16", direction: "up", causes: ["carb_loading"] } };
  assert.match(hintText(), /Wasser vom Kohlenhydrat-Laden: zählt nicht im Gewichtstrend$/);
  reads.energy = { water_hint: { date: "2026-11-10", direction: "up", causes: ["salt"] } };
  assert.equal(hintText(), "GewichtGarmin Connect · 2026-11-16", "a hint of another weigh-in says nothing");
  // Without an energy read the body view starts it; with one it does not.
  reads.energy = null;
  reads.loaded = [];
  rows([["2026-11-15", 15]]);
  assert.deepEqual([...reads.loaded], [""]);
  reads.energy = { water_hint: null };
  reads.loaded = [];
  rows([["2026-11-15", 15]]);
  assert.deepEqual([...reads.loaded], []);
  reads.energy = null;
  // The fat-free mass is derived from the two values and has no pencil.
  assert.equal(textOf(shown[2].children[0]), "Fettfreie Masse");
  assert.equal(textOf(shown[2].children[1]), "68 kg");
  assert.equal(shown[2].children[2].children.length, 0);
  // The folds win a shared day and an older entry.
  shown = rows([["2026-11-10", 15]]);
  assert.equal(textOf(shown[1].children[0]), "KörperfettEingetragen (Hautfalten) · 2026-11-10");
  assert.equal(textOf(shown[1].children[1]), "13.9 %");
  // Without any own value the row shows the device value in use with its source (#3930), never the profile's 18.5 %,
  // and no lean mass is derived from it.
  reads.skinfolds = { measurements: [] };
  shown = rows([]);
  assert.equal(textOf(shown[1].children[0]), "KörperfettGarmin Connect · 2026-11-17");
  assert.equal(textOf(shown[1].children[1]), "22 %");
  // Without a device value either the row keeps the dash.
  const none = { preferred_providers: { weight_kg: "garmin" }, windows: { "12w": { start: "2026-10-01", end: "2026-11-17", metrics: { weight_kg: [series("garmin", "Garmin Connect", [["2026-11-16", 80]])], body_fat_pct: [] } } } };
  renderBodyAnalysis(none);
  assert.equal(textOf(root.children[0].children[0].children[1].children[1].children[1]), "\u2014");
  // Weight, body fat, the energy goal (#3547), the meals per day (#5010) and Mahlzeitenvorschläge (#5085), no lean mass.
  assert.equal(shown.length, 5);
  assert.equal(textOf(shown[4].children[0]), "Mahlzeitenvorschläge");
  assert.equal(textOf(shown[2].children[0]), "Energieziel");
  assert.equal(textOf(shown[2].children[1]), "nicht gesetzt");
  assert.equal(shown[2].children[2].children[0].label, "Energieziel festlegen");
  assert.equal(textOf(shown[3].children[0]), "Mahlzeiten pro Tag");
  assert.equal(textOf(shown[3].children[1]), "nicht gesetzt");
  assert.equal(shown[3].children[2].children[0].label, "Mahlzeiten pro Tag festlegen");
  const unknown = bodyFoldFat({ measurements: [{ date: "2026-11-15", body_fat_pct: null }] }, null);
  assert.equal(`${unknown.text} ${unknown.note}`, "unbekannt ohne Geburtsjahr");
  assert.equal(bodyFoldFat(null, null), null);
  // #4455: a failed skinfold read shows the failure with a retry, never an older own value.
  assert.deepEqual({ ...bodyFoldFat({ failed: true }, { date: "2026-11-15", value: 15 }) }, { text: "nicht geladen", failed: true });
  reads.skinfolds = { failed: true };
  shown = rows([["2026-11-13", 14.3]]);
  assert.equal(textOf(shown[1].children[1]), "nicht geladen");
  assert.equal(shown[1].children[2].children[0].label, "Erneut laden");
  assert.equal(textOf(shown[2].children[0]), "Energieziel", "no lean mass without a KFA");
  // #4455: the lean mass is the energy view's own when it rests on the same body fat.
  reads.skinfolds = { measurements: [{ date: "2026-11-10", body_fat_pct: 13.9 }] };
  reads.energy = { body: { date: "2026-11-10", body_fat_pct: 13.9, lean_mass_kg: 69.4 } };
  shown = rows([]);
  assert.equal(textOf(shown[2].children[1]), "69.4 kg");
  reads.energy = { body: { date: "2026-11-03", body_fat_pct: 15, lean_mass_kg: 66 } };
  assert.equal(textOf(rows([])[2].children[1]), `${80 * (1 - 13.9 / 100)} kg`, "another body fat: weight x (1 - KFA)");
  // #4799: Garmin's other scale values follow, one read-only row each, the Energieziel last.
  const composition = {
    muscle_mass: { value: 61.2, unit: "kg", date: "2026-11-16", source: "Garmin Connect" },
    visceral_fat: { value: 7, unit: "rating", date: "2026-11-16", source: "Garmin Connect" },
    metabolic_age: { value: 34, unit: "years", date: "2026-11-16", source: "Garmin Connect" },
  };
  reads.energy = null;
  renderBodyAnalysis({ ...body([]), composition });
  const table = root.children[0].children[0].children[1].children;
  assert.deepEqual(table.slice(3).map((row) => textOf(row.children[0])), ["MuskelmasseGarmin Connect · 2026-11-16", "ViszeralfettGarmin Connect · 2026-11-16", "StoffwechselalterGarmin Connect · 2026-11-16", "Energieziel", "Mahlzeiten pro Tag", "Mahlzeitenvorschläge"]);
  assert.deepEqual(table.slice(3, 6).map((row) => textOf(row.children[1])), ["61.2 kg", "7 ", "34 Jahre"]);
  assert.equal(table[3].children[2].children.length, 0, "no pencil");
  assert.equal(rows([]).length, 6, "no composition, no rows");
});

test("the skinfold preview gives Jackson-Pollock body fat as the server does (#3402)", () => {
  const { skinfoldBodyFat } = extractFunctions(["body-charts.js", "energy.js"], ["SKINFOLD_DENSITY", "skinfoldBodyFat"]);
  // The server's worked value (e2e/skinfolds.spec.js): men, 16/20/17 mm at 40 years give 17.1 %.
  assert.equal(skinfoldBodyFat("male", [16, 20, 17], 40), 17.1);
  assert.equal(skinfoldBodyFat("male", [16, 20, 0], 40), null, "an empty fold gives no value");
  assert.equal(skinfoldBodyFat("female", [16, 20, 17], 17), null, "an age outside 18-80 gives none");
});

test("an entered weight shows beside the preferred source and wins its own day", () => {
  const { bodyOverviewReading } = extractFunctions(["body-charts.js", "energy.js"], ["bodySourceShown", "bodyOverviewLatest", "bodyFoldFat", "bodyOverviewReading"], {
    isPreferredSource: (item, preferred) => item.source_provider === preferred,
    analysisValidPoint: (p) => p.value != null, dateLabel: (v) => v, skinfoldRead: null, bodyEntryPreview: {},
  });
  const series = (provider, points) => ({ source_provider: provider, points: points.map(([date, value]) => ({ date, value, observed_at: date })) });
  const body = (local) => ({ windows: { "14d": { start: "2026-11-01", end: "2026-11-14", metrics: { weight_kg: [
    series("garmin", [["2026-11-12", 71.2]]), series("wahoo", [["2026-11-14", 90]]), series(null, local),
  ] } } } });
  const shown = (local) => `${bodyOverviewReading("weight_kg", body(local), { weight_kg: "garmin" }).value} kg`;
  // Wahoo is not the preferred source; a newer local entry is the latest weight.
  assert.equal(shown([["2026-11-13", 72.5]]), "72.5 kg");
  // On its own day the entry wins over the scale's measurement.
  assert.equal(shown([["2026-11-12", 72.5]]), "72.5 kg");
  // A measurement of a later day is the newest.
  assert.equal(shown([["2026-11-11", 72.5]]), "71.2 kg");
});

test("a saved or removed entry shows at once and a removal falls back to the next reading (#4378)", () => {
  const context = { isPreferredSource: (item, preferred) => item.source_provider === preferred, analysisValidPoint: (p) => p.value != null, dateLabel: (v) => v, skinfoldRead: null, bodyEntryPreview: {} };
  const resets = [];
  const { bodyOverviewReading, previewBodyEntry } = extractFunctions(["body-charts.js", "energy.js"], ["bodySourceShown", "bodyOverviewLatest", "bodyFoldFat", "bodyOverviewReading", "BODY_PREVIEW_METRICS", "previewBodyEntry"], {
    ...context, state: { data: {} }, renderBodyAnalysis: () => {}, resetSkinfolds: () => resets.push(true),
    get bodyEntryPreview() { return context.bodyEntryPreview; }, set bodyEntryPreview(value) { context.bodyEntryPreview = value; },
  });
  const series = (provider, points) => ({ source_provider: provider, points: points.map(([date, value]) => ({ date, value, observed_at: date })) });
  const body = { windows: { "14d": { start: "2026-11-01", end: "2026-11-14", metrics: { weight_kg: [series("garmin", [["2026-11-12", 71.2]]), series(null, [["2026-11-13", 72.5]])] } } } };
  const shown = () => bodyOverviewReading("weight_kg", body, { weight_kg: "garmin" }).value;
  previewBodyEntry("/api/body/weight", { date: "2026-11-13", kg: "78,4" });
  assert.equal(shown(), 78.4);
  previewBodyEntry("/api/body/weight", { date: "2026-11-14", kg: "79" });
  assert.equal(shown(), 79);
  previewBodyEntry("/api/body/weight/remove", { date: "2026-11-13", confirmed: true });
  assert.equal(shown(), 71.2);
  // A skinfold path has no shown value to preview: its read is dropped.
  previewBodyEntry("/api/body/skinfolds", { date: "2026-11-13", folds_mm: {} });
  assert.equal(shown(), 71.2);
  assert.equal(resets.length, 1);
});

test("of two overlapping body re-reads only the newest answer is applied (#4378)", async () => {
  const answers = [];
  const state = { data: { body_history: "old" } };
  const toasts = [];
  const { bodyEntryChanged } = extractFunctions(["body-charts.js", "energy.js"], ["bodyReadGeneration", "bodyEntryChanged"], {
    state, bodyEntryPreview: { weight_kg: { date: "d", value: 1 } }, resetEnergy() {}, renderDiaryEnergy() {}, renderBodyAnalysis() {},
    api: () => new Promise((resolve) => answers.push(resolve)), toast: (message) => toasts.push(message),
  });
  const first = bodyEntryChanged();
  const second = bodyEntryChanged();
  answers[1]("second");
  await second;
  answers[0]("first");
  await first;
  assert.equal(state.data.body_history, "second");
  assert.deepEqual(toasts, []);
});

test("'Offene Kalorien' head the diary's energy card, else a link to the goal (#3547, #3703)", async () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const opened = [];
  const { energyGoalStrip, energyGoalText, energyPlanGoal } = extractFunctions(["body-charts.js", "energy.js"], ["ENERGY_GOAL_NAMES", "energyGoalText", "energyProtectionText", "energyReasonText", "energyGoalStrip", "energyPlanGoal"], {
    h, formatWhole: (v) => String(v), openEnergyGoalDialog: () => opened.push("dialog"),
    AppRouter: { navigate: async (route) => { opened.push(route); } },
  });
  const goal = { goal: "lose", goal_kcal: 500, source: "katch_mcardle", total_kcal: 2400, target_kcal: 1900, eaten_kcal: 1200, remaining_kcal: 700 };
  const read = { day_partial: true, rows: [], goal };
  const strip = energyGoalStrip(read);
  assert.equal(strip.dataset.energyGoal, "lose");
  assert.equal(textOf(strip.children[0]), "Offene Kalorien700 kcal");
  assert.equal(strip.children[1].max, "1900");
  assert.equal(strip.children[1].value, "1200");
  // Exactly two short items: what was eaten and today's target with the goal's wording.
  assert.deepEqual(strip.children[2].children.map(textOf), ["gegessen 1200", "Ziel bis jetzt 1900 · Defizit 500"]);
  // Above the goal, a surplus goal and hold, which names no deficit or surplus.
  const over = energyGoalStrip({ day_partial: false, rows: [], goal: { ...goal, goal: "build", goal_kcal: 300, source: "device", target_kcal: 2700, eaten_kcal: 2900, remaining_kcal: -200 } });
  assert.equal(textOf(over.children[0]), "Offene Kalorien200 kcal über Ziel");
  assert.deepEqual(over.children[2].children.map(textOf), ["gegessen 2900", "Ziel heute 2700 · Überschuss 300"]);
  const hold = energyGoalStrip({ ...read, goal: { ...goal, goal: "hold", goal_kcal: 0, target_kcal: 2400, remaining_kcal: 1200 } });
  assert.deepEqual(hold.children[2].children.map(textOf), ["gegessen 1200", "Ziel bis jetzt 2400"]);
  assert.equal(energyGoalStrip({ ...read, goal: { ...goal, source: null, total_kcal: null, target_kcal: null, remaining_kcal: null } }).dataset.energyGoal, "pending");
  // Over the target the bar turns orange (#5085).
  assert.equal(over.className, "energy-goal is-over");
  assert.equal(strip.className, "energy-goal");
  // #5069: with a plan the row on the total so far says "bis jetzt"; the row "mit Plan" stands in the closed "Tag mit Plan" (#5085).
  assert.equal(textOf(energyGoalStrip(read, true).children[0]), "Offene Kalorien bis jetzt700 kcal");
  assert.equal(textOf(energyGoalStrip(read, false).children[0]), "Offene Kalorien700 kcal", "without drafts as before");
  // #5109: today's target is the expected day end, named by the goal's basis; a past day stays "Ziel heute".
  const expected = { ...read, goal: { ...goal, basis: "expected", total_kcal: 2750, target_kcal: 2250, remaining_kcal: 1050 } };
  assert.deepEqual(energyGoalStrip(expected).children[2].children.map(textOf), ["gegessen 1200", "Ziel heute ≈ 2250 · Defizit 500"]);
  assert.equal(textOf(energyGoalStrip(expected, true).children[0]), "Offene Kalorien1050 kcal", "drafts: no longer bis jetzt");
  const soFar = { ...read, goal: { ...goal, basis: "so_far" } };
  assert.equal(textOf(energyGoalStrip(soFar, true).children[0]), "Offene Kalorien bis jetzt700 kcal");
  assert.deepEqual(energyGoalStrip(soFar).children[2].children.map(textOf), ["gegessen 1200", "Ziel bis jetzt 1900 · Defizit 500"]);
  const past = { day_partial: false, rows: [], goal: { ...goal, basis: "day" } };
  assert.deepEqual(energyGoalStrip(past).children[2].children.map(textOf), ["gegessen 1200", "Ziel heute 1900 · Defizit 500"]);
  const plan = (value) => ({ against_targets: { kcal: { value, target: 3400 } }, eaten: { kcal: 1400 }, proposed: { kcal: value - 1400 } });
  const ahead = energyPlanGoal(plan(2580));
  assert.equal(ahead.className, "energy-goal");
  assert.equal(textOf(ahead.children[0]), "Offene Kalorien mit Plan820 kcal");
  assert.deepEqual([ahead.children[1].max, ahead.children[1].value], ["3400", "2580"]);
  assert.deepEqual(ahead.children[2].children.map(textOf), ["gegessen 1400 + geplant 1180", "Ziel ganzer Tag 3400"]);
  // Over the whole day's target it says so in orange, the bar full; a plan that drops under it is no longer over.
  const planOver = energyPlanGoal(plan(3500));
  assert.equal(planOver.className, "energy-goal is-over");
  assert.equal(textOf(planOver.children[0]), "Offene Kalorien mit Plan100 kcal über Ziel");
  assert.equal(planOver.children[1].value, "3400");
  assert.equal(energyPlanGoal(plan(3300)).className, "energy-goal");
  assert.equal(energyPlanGoal({ against_targets: { kcal: { value: null, target: 3400 } } }), null, "an unknown total");
  assert.equal(energyPlanGoal(null), null);
  // No goal: the button opens the goal dialog over the diary (#3930).
  const none = energyGoalStrip({ ...read, goal: null });
  assert.equal(textOf(none), "Ziel festlegen");
  none.children[0].fire("click");
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(opened, ["dialog"]);
  // #4580: the row names the week's balance for a lose goal only.
  assert.equal(energyGoalText({ energy_goal: "lose", energy_goal_kcal: "500" }), "Abnehmen, 500 kcal/Tag, Wochenausgleich");
  assert.equal(energyGoalText({ energy_goal: "build", energy_goal_kcal: "300" }), "Aufbauen, 300 kcal/Tag");
  assert.equal(energyGoalText({ energy_goal: "hold" }), "Halten");
  // #4580: the reason sits as a small line under the label, lose goal only; the aim is the day's own deficit.
  const label = (reason, effective, extra = {}) => energyGoalStrip({ ...read, ...extra, goal: { ...goal, effective_kcal: effective, reason } }).children[0].children[0];
  assert.equal(textOf(label({ kind: "none" }, 500)), "Offene Kalorien");
  assert.equal(label({ kind: "none" }, 500).children.length, 1, "no reason, no extra line");
  assert.equal(textOf(label({ kind: "key_session_tomorrow", unit: { name: "Langer Lauf", sport: "run" } }, 0)), "Offene Kalorienkein Defizit · morgen Langer Lauf");
  assert.equal(textOf(label({ kind: "competition", in_days: 2 }, 0)), "Offene Kalorienkein Defizit · Wettkampf in 2 Tagen");
  assert.equal(textOf(label({ kind: "competition", in_days: 1 }, 0)), "Offene Kalorienkein Defizit · Wettkampf morgen");
  assert.equal(textOf(label({ kind: "balance" }, 700)), "Offene Kalorien700 Defizit · Ausgleich");
  assert.equal(textOf(label({ kind: "availability" }, 520)), "Offene Kalorien520 Defizit · gekappt");
  assert.equal(label({ kind: "balance" }, 700).children[1].tag, "small");
  const build = energyGoalStrip({ ...read, goal: { ...goal, goal: "build", reason: { kind: "balance" } } });
  assert.equal(build.children[0].children[0].children.length, 1, "a build goal has no reason");
  // The hint for the shown day whose deficit puts the energy availability under 30; none otherwise.
  const week = { days: [{ date: "2026-12-01", below_30: true }, { date: "2026-12-02", below_30: false }, { date: "2026-12-03", below_30: null }] };
  const hint = (day) => energyGoalStrip({ ...read, day, goal: { ...goal, week } }).children[3];
  assert.equal(textOf(hint("2026-12-01")), "Energieverfügbarkeit unter 30");
  assert.equal(hint("2026-12-02"), undefined);
  assert.equal(hint("2026-12-03"), undefined);
  assert.equal(hint("2026-12-09"), undefined);
});

test("the week strip shows a bar per day with the cap mark, protected days in words and the capped sum (#4580)", () => {
  const { h, diaryFold } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode", "DIARY_FOLD_STORE", "diaryFolds", "diaryFold"], { document: fakeDocument() });
  const AppFormat = require("../public/format.js");
  const { energyWeekCard, energyWeekSummary } = extractFunctions(["body-charts.js", "energy.js"], ["ANALYSIS_PERIODS", "analysisPeriod", "verlaufPeriod", "verlaufHead", "deficitDay", "energyProtectionText", "ENERGY_WEEKDAYS", "energyWeekSummary", "energyWeekRow", "energyWeekCard"], {
    h, diaryFold, formatWhole: (v) => AppFormat.number(Math.round(v), { digits: 0 }),
  });
  const days = [
    { date: "2026-11-30", deficit_kcal: 750, protected: false, reason: { kind: "balance" }, below_30: false },
    { date: "2026-12-01", deficit_kcal: 520, protected: false, reason: { kind: "availability" }, below_30: true },
    { date: "2026-12-02", deficit_kcal: 0, protected: true, reason: { kind: "key_session_tomorrow", unit: { name: "Schwelle", sport: "ride" } }, below_30: false },
    { date: "2026-12-03", deficit_kcal: 375, protected: false, reason: { kind: "balance" }, below_30: false },
    { date: "2026-12-04", deficit_kcal: 0, protected: true, reason: { kind: "competition", in_days: 2 }, below_30: false },
    { date: "2026-12-05", deficit_kcal: 0, protected: true, reason: { kind: "competition", in_days: 1 }, below_30: false },
    { date: "2026-12-06", deficit_kcal: 750, protected: false, reason: { kind: "balance" }, below_30: false },
  ];
  const week = { days, capped: true, mean_kcal: 342 };
  assert.equal(energyWeekSummary(week, 500), "2.395 statt 3.500 · Ø 342 pro Tag");
  assert.equal(energyWeekSummary({ ...week, capped: false, days: days.slice(0, 2) }, 500), "1.270 · Ø 342 pro Tag");
  const card = energyWeekCard({ goal: { goal: "lose", goal_kcal: 500, week } });
  // Closed it names the capped sum (#5069); the rows carry the dates.
  assert.equal(textOf(card.children[0]), "Defizit der Woche2.395 statt 3.500 · Ø 342 pro Tag");
  assert.equal(card.dataset.fold, "energyWeek");
  const rows = card.children[1].children;
  assert.equal(rows.length, 7);
  // The bar is the deficit of the cap 750 (1.5 x 500); a cap day and a floor day are orange, the rest plain.
  const bar = (row) => row.children[1].children[0];
  assert.deepEqual([750, 520, 375].map((_, i) => bar(rows[[0, 1, 3][i]]).style.width), ["100%", `${(520 / 750) * 100}%`, "50%"]);
  assert.deepEqual([0, 1, 3].map((i) => bar(rows[i]).className), ["energy-week-fill is-cap", "energy-week-fill is-cap", "energy-week-fill"]);
  assert.equal(textOf(rows[0].children[0]), "Mo 30.11.");
  assert.equal(textOf(rows[1].children[3]), "Energieverfügbarkeit unter 30");
  // A protected day is hatched, has no bar and names its reason in words.
  assert.deepEqual([2, 4, 5].map((i) => [rows[i].className, bar(rows[i]).className, textOf(rows[i].children[1]), textOf(rows[i].children[2])]), [
    ["is-protected", "energy-week-in", "morgen Schwelle", "0"],
    ["is-protected", "energy-week-in", "Wettkampf in 2 Tagen", "0"],
    ["is-protected", "energy-week-in", "Wettkampf morgen", "0"],
  ]);
  assert.equal(energyWeekCard({ goal: { goal: "hold", week } }), null);
  assert.equal(energyWeekCard({ goal: { goal: "lose", week: null } }), null);
});

const DEFICIT_CARD_FUNCTIONS = ["energyFatSharePrior", "energyFatShareRule", "DEFICIT_UNCERTAINTY", "DEFICIT_GOAL_STATUS", "deficitDecimal", "deficitSigned", "deficitDay", "deficitSpan", "deficitGoalBar", "deficitBoxes", "deficitText", "ESTIMATE_MISSING", "deficitIntake", "deficitSpanDays", "deficitFatBox", "ANALYSIS_PERIODS", "analysisPeriod", "verlaufPeriod", "verlaufHead", "energyKcalText", "energyFlaggedText", "deficitProjection", "energyGuardNotes", "energyDeficitCard"];

test("Verlauf's deficit card: hero, goal marker, boxes and text agree, measured and the prior alone (#3548, #3555)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const AppFormat = require("../public/format.js");
  const { energyDeficitCard: drawDeficit } = extractFunctions(["body-charts.js", "energy.js"], ["energyKcalRange", "energyKcalSpan", "energyInfoId", "energyInfoButton", ...DEFICIT_CARD_FUNCTIONS], {
    h, AppFormat, formatWhole: (v) => AppFormat.number(Math.round(v), { digits: 0 }),
    bindAnalysisPopover: (button, info) => { button.dataset.popoverTarget = info.id; },
  });
  // The read holds the card per period (#3704); these tests draw the 4 weeks'.
  const energyDeficitCard = ({ deficit, ...read }) => drawDeficit({ ...read, fit_scale: { "28d": { deficit } } }, "28d");
  const measured = { days: 28, deficit_kcal: 565, band_kcal: 235, method: "measured", span_days: 28, weight_start_kg: 91.2, weight_end_kg: 89.2, weight_change_kg: -2.0, fat_pct_start: 15.5, fat_pct_end: 14.1, fat_date_start: "2026-10-07", fat_date_end: "2026-11-13", weight_last_kg: 89.2, fat_change_kg: -1.6, fat_share_pct: 80, fat_share: { share_pct: 80, prior_pct: 70, measured_pct: 28 }, stored_kcal: -15820, uncertainty: "fat_share", total_kcal: 3800, device_total_kcal: 3100, goal: { goal: "lose", goal_kcal: 500, status: "in" } };
  const rows = [{ source: "device", label: "Garmin" }];
  const card = energyDeficitCard({ rows, deficit: measured });
  assert.equal(card.dataset.energyDeficit, "measured");
  // One title row for every Verlauf card: the title left, the period right (#3704).
  assert.equal(textOf(card.children[0]), "Defizit aus Gewicht und Körperfett4 Wochen");
  assert.equal(card.children[0].className, "verlauf-head");
  assert.match(textOf(card.children[1]), /^≈ 565 kcalpro Tag aus den Reserven330–800/);
  assert.equal(textOf(card.children[3]), "Ziel: 500 kcal Defizit · ✓ im Ziel");
  // #4580: the goal marker and label take the effective aim (the 28 days' mean) where the read has one.
  const aimed = energyDeficitCard({ rows, deficit: { ...measured, goal: { ...measured.goal, effective_kcal: 263, status: "over" } } });
  assert.match(textOf(aimed.children[3]), /^Ziel: 263 kcal Defizit/);
  // #3596: the bar's span and markers carry their positions (330–800 with the goal 500 and the
  // estimate 565 on a 230–900 scale), on each element's own style, as a browser applies them.
  const [band, estimate, target] = card.children[2].children;
  const at = (kcal) => `${((kcal - 230) / (900 - 230)) * 100}%`;
  assert.deepEqual([band.style.left, estimate.style.left, target.style.left], [at(330), at(565), at(500)]);
  assert.equal(band.style.width, `calc(${at(800)} - ${at(330)})`);
  assert.ok(Object.hasOwn(band.style, "setProperty") || typeof band.style.setProperty === "function", "the element keeps its own style object");
  const boxes = card.children[4].children.map(textOf);
  // #3598: an end weight that differs from the last weigh-in at the shown precision is named "aktuell".
  const current = energyDeficitCard({ rows, deficit: { ...measured, weight_last_kg: 89.4 } });
  assert.equal(textOf(current.children[4].children[0]), "Gewicht−2,0 kg91,2 → 89,2 kg (aktuell)");
  // #3598: the readings span the phase, so the Körperfett box names its own dates.
  // #3704: Gewicht and Körperfett are built alike: title, change, from → to, dates.
  assert.deepEqual(boxes, ["Gewicht−2,0 kg91,2 → 89,2 kg", "Körperfett−1,4 %-Pkt.15,5 → 14,1 %07.10. → 13.11.", "davon Fett≈ 1,6 kg≈ 80 % · Faustregel 70 %, zu 28 % gemessen", "pro Tag≈ 565 kcal15.820 kcal ÷ 28 Tage"]);
  const dated = energyDeficitCard({ rows, deficit: { ...measured, weight_start_kg: 92.2, weight_end_kg: 88.8, weight_change_kg: -3.4, weight_last_kg: 88.8, weight_date_start: "2026-10-22", weight_date_end: "2026-11-18" } });
  assert.deepEqual(dated.children[4].children.slice(0, 2).map((box) => box.children.map(textOf)), [["Gewicht", "−3,4 kg", "92,2 → 88,8 kg", "22.10. → 18.11."], ["Körperfett", "−1,4 %-Pkt.", "15,5 → 14,1 %", "07.10. → 13.11."]]);
  // #3739: a long period's ends are its edge means, marked "Ø", with their mean dates and no "aktuell".
  const edges = energyDeficitCard({ rows, deficit: { ...measured, days: 91, edge_weighins: [12, 9], weight_start_kg: 93.5, weight_end_kg: 89.1, weight_change_kg: -4.4, weight_last_kg: 88.6, weight_date_start: "2026-08-27", weight_date_end: "2026-11-13" } });
  assert.deepEqual(edges.children[4].children[0].children.map(textOf), ["Gewicht", "−4,4 kg", "Ø 93,5 → Ø 89,1 kg", "27.08. → 13.11."]);
  // #3618 item 4: the weight box shows the fitted change the fat box takes 80 % of (−2,08 → −2,1 and
  // −1,7), not the difference of the rounded ends (−2,0).
  const fitted = energyDeficitCard({ rows, deficit: { ...measured, weight_change_kg: -2.1, fat_change_kg: -1.7 } });
  assert.deepEqual(fitted.children[4].children.slice(0, 3).map(textOf), ["Gewicht−2,1 kg91,2 → 89,2 kg", "Körperfett−1,4 %-Pkt.15,5 → 14,1 %07.10. → 13.11.", "davon Fett≈ 1,7 kg≈ 80 % · Faustregel 70 %, zu 28 % gemessen"]);
  // #3606: two lines, the facts the boxes lack.
  assert.equal(textOf(card.children[5]), "Echter Verbrauch: ≈ 3.800 kcal am Tag (Garmin: 3.100).");
  assert.equal(textOf(card.children[6]), "Unsicher vor allem: Fettanteil (Faustregel und Messungen).");
  // #4593: the 4 weeks' line run to the next A competition, plain, before the uncertainty line, with the
  // availability and loss rate notes beside it; the card has none of it without a projection.
  const projection = { kg: 71.8, band_kg: 0.9, date: "2026-04-12", competition: "Stadtlauf" };
  const projected = energyDeficitCard({ rows, deficit: { ...measured, projection }, loss_rate: { pct_per_week: 1.3, limit_pct_per_week: 1, fast: true } });
  assert.equal(textOf(projected.children[6]), "bei diesem Tempo ≈ 71,8 kg (± 0,9) am 12.04. · Stadtlauf");
  assert.equal(projected.children[6].dataset.goalProjection, "");
  assert.match(textOf(projected.children[7]), /^Gewicht fällt 1,3 %\/Woche · schneller als 1 %$/);
  assert.equal(textOf(projected.children[8]), "Unsicher vor allem: Fettanteil (Faustregel und Messungen).");
  assert.equal(card.children.length, 7, "no projection, no line and no notes");
  // #3684: the prior follows Forbes at the current fat mass; the box and the sentence name it.
  const forbes = energyDeficitCard({ rows, deficit: { ...measured, fat_share: { share_pct: 63, prior_pct: 57, prior_source: "forbes", measured_pct: 28 } } });
  assert.match(textOf(forbes.children[4].children[2]), /Forbes 57 %, zu 28 % gemessen$/);
  assert.equal(textOf(forbes.children[6]), "Unsicher vor allem: Fettanteil (Forbes und Messungen).");
  // #3606: the read's distance class colours the card; without a goal there is none.
  assert.equal(card.dataset.goalDistance, undefined, "the fixture's goal has no distance class yet");
  const far = energyDeficitCard({ rows, deficit: { ...measured, goal: { ...measured.goal, status: "over", distance: "far" } } });
  assert.equal(far.dataset.goalDistance, "far");
  const unknown = energyDeficitCard({ rows, deficit: { ...measured, device_total_kcal: null } });
  assert.equal(textOf(unknown.children[5]), "Echter Verbrauch: ≈ 3.800 kcal am Tag.");
  // #3603 ("Nur Waage"): without logged meals the card keeps the store; the expenditure says why it is missing.
  const scaleOnly = energyDeficitCard({ rows, deficit: { ...measured, total_kcal: null, expenditure_missing: "intake_days" } });
  assert.match(textOf(scaleOnly.children[1]), /^≈ 565 kcal/);
  assert.equal(textOf(scaleOnly.children[5]), "Echter Verbrauch: braucht erfasste Mahlzeiten.");
  // #3604: the intake from weight and activity, labelled an estimate, with its span and calibration;
  // without one the reason.
  const estimated_intake = { kcal: 2100, band_kcal: 230, calibration_end: "2026-09-19", calibration_age_days: 56, missing: null };
  const estimated = energyDeficitCard({ rows, deficit: { ...measured, total_kcal: null }, estimated_intake });
  assert.equal(textOf(estimated.children[6]), "Geschätzte Aufnahme aus Gewicht und Aktivität: ≈ 2.100 kcal am Tag (1.870–2.330) (erfasst bis 19.09.).");
  const stale = { ...estimated_intake, kcal: null, band_kcal: null, missing: "calibration_age" };
  const none = energyDeficitCard({ rows, deficit: { ...measured, total_kcal: null }, estimated_intake: stale });
  assert.equal(textOf(none.children[6]), "Geschätzte Aufnahme: keine Schätzung, letzte Erfassung zu lange her (erfasst bis 19.09.).");
  assert.equal(none.children[6].dataset.estimatedIntake, "calibration_age");
  // #3614: an unstable window is an estimate and names the weight step.
  const unstable = energyDeficitCard({ rows, deficit: { ...measured, uncertainty: "unstable" } });
  assert.equal(textOf(unstable.children[5]), "Geschätzter Verbrauch: ≈ 3.800 kcal am Tag (Garmin: 3.100).");
  assert.equal(textOf(unstable.children[6]), "Unsicher vor allem: Wasser im Gewicht, die Wochen widersprechen sich.");
  // The prior alone: one measurement, the rule of thumb's share, a surplus, and no goal.
  const prior = { ...measured, method: "prior", deficit_kcal: -300, stored_kcal: 8400, weight_start_kg: 70, weight_end_kg: 71, weight_change_kg: 1, weight_last_kg: 71, fat_pct_start: null, fat_date_start: null, fat_pct_end: 12, fat_change_kg: 0.7, fat_share_pct: 70, fat_share: { share_pct: 70, prior_pct: 70, measured_pct: 0 }, goal: null };
  const surplus = energyDeficitCard({ rows, deficit: prior });
  assert.equal(textOf(surplus.children[0]), "Defizit aus Gewicht und Körperfett4 Wochen");
  assert.match(textOf(surplus.children[1]), /pro Tag in die Speicher/);
  assert.deepEqual(surplus.children[2].children.map(textOf), ["Gewicht+1,0 kg70,0 → 71,0 kg", "Körperfett–nur eine Messungvom 13.11.","davon Fett≈ 0,7 kg≈ 70 % · Faustregel 70 %", "pro Tag≈ 300 kcal8.400 kcal ÷ 28 Tage"]);
  assert.equal(textOf(surplus.children[3]), "Echter Verbrauch: ≈ 3.800 kcal am Tag (Garmin: 3.100).");
  assert.equal(surplus.dataset.goalDistance, undefined, "no goal, no distance class");
  // A last reading before the period stands alone, named (#4037).
  const earlier = energyDeficitCard({ rows, deficit: { ...prior, fat_pct_end: 12, fat_date_end: "2026-10-10", fat_last_only: true } });
  assert.equal(textOf(earlier.children[2].children[1]), "Körperfett–12,0 %Letzte Messung 10.10.");
  // Two readings that do not weigh yet keep the rule of thumb but are not "missing" (Gitar on #3581).
  const light = energyDeficitCard({ rows, deficit: { ...measured, method: "prior", fat_share: { share_pct: 70, prior_pct: 70, measured_pct: 0 } } });
  assert.equal(textOf(light.children[4].children[1]), "Körperfett−1,4 %-Pkt.15,5 → 14,1 %07.10. → 13.11.");
  // The flagged-meal values of the latest 28 days sit behind the card's "i" (#3704).
  const flaggedRead = { rows, flagged: { days: 2, unflagged: { total_kcal: 2650, total_band_kcal: 130, end: "2026-10-24" }, corrected: null, bias_pct: null } };
  const [, info, tooltip] = energyDeficitCard({ ...flaggedRead, deficit: measured }).children[0].children;
  assert.equal(textOf(info), "i");
  assert.equal(textOf(tooltip), "Verbrauch, Ø 28 Tage, ohne geschätzte Tage (bis 24.10.): 2.650 kcal (2.520–2.780) · mit gelernter Korrektur: noch nicht gelernt");
  assert.equal(energyDeficitCard({ ...flaggedRead, deficit: measured }).children.length, card.children.length, "no table under the card");
  assert.equal(energyDeficitCard({ rows, deficit: measured, flagged: { days: 0 } }).children[0].children.length, 2, "no flagged day, no i");
  // A span reaching past 0 into a surplus is signed, not clamped (Gitar on #3562).
  const small = energyDeficitCard({ rows, deficit: { ...measured, deficit_kcal: 100, band_kcal: 235 } });
  assert.match(textOf(small.children[1]), /−135 bis 335zwischen −135 und 335 kcal$/);
  assert.equal(energyDeficitCard({ rows, deficit: null }), null);
});

const ENERGY_CARD_FUNCTIONS = ["ENERGY_INSUFFICIENT", "ENERGY_STEP_SOURCES", "ENERGY_PARTS", "ENERGY_LEARNED", "energyRowParts", "FIT_SOURCE_NAMES", "energyFitSigned", "energyKcalRange", "energyKcalSpan", "energyKcal", "energyNeatInputs", "energyBodyText", "energyInfoItems", "energyBiasText", "energyInfoId", "ENERGY_DAY_NOTE", "energyInfoButton", "energyStandNote", "energyTefNote", "energyInfo", "energySplitValue", "energyPartText", "energySplitBar", "energySourceName", "energyGuardNotes", "energyTomorrowLine", "energySessionRow", "energyUsage"];
const ENERGY_CARD_GLOBALS = (h) => ({
  bindAnalysisPopover: (button, info) => { button.dataset.popoverTarget = info.id; },
  h, formatWhole: (v) => String(v), dateLabel: (v) => v, analysisValue: (v, unit) => `${v} ${unit}`, AppFormat: require("../public/format.js"),
});

test("the diary's usage card draws the outlined source's parts, its day total and the info behind the small i (#3252, #3703)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const { energyUsage, energyGuardNotes, energyTomorrowLine, energyInfoItems, energyDeficitCard } = extractFunctions(["body-charts.js", "energy.js"], [...ENERGY_CARD_FUNCTIONS, ...DEFICIT_CARD_FUNCTIONS], ENERGY_CARD_GLOBALS(h));
  const split = { resting_kcal: 1839, neat_kcal: 250, sport_kcal: 350, tef_kcal: 250 };
  const read = {
    end: "2026-11-14", windows: ["2026-11-07", "2026-11-14"], best: "katch_mcardle", outlined: "katch_mcardle", day_partial: true,
    fit: { shared_windows: 4, windows: 12, min_windows: 4, reference_band_kcal: 120 },
    rows: [
      { source: "katch_mcardle", resting_kcal: 1839, resting_band_kcal: 219, total_kcal: 2689, total_band_kcal: 227, errors_kcal: [null, 11], mean_error_kcal: 11, split },
      { source: "cunningham", resting_kcal: 1996, resting_band_kcal: 233, total_kcal: 2846, total_band_kcal: 241, errors_kcal: [null, 146], mean_error_kcal: 146 },
      { source: "device", label: "Synthetic Watch", resting_kcal: 1745, total_kcal: 2300, errors_kcal: [null, null], mean_error_kcal: null, split: { resting_kcal: 1745, neat_kcal: 300, sport_kcal: 255, tef_kcal: null } },
      { source: "own", resting_kcal: 1850, resting_band_kcal: 150, total_kcal: 2700, total_band_kcal: 120 },
    ],
    basis: { days: 28, complete_days: 24, insufficient: null },
    body: { source: "skinfold", label: "Hautfalten", date: "2026-11-04", body_fat_pct: 15, lean_mass_kg: 68 },
  };
  const card = energyUsage(read);
  // #3252: how the values come about sits behind the small "i", beside the heading.
  const [title, info, tooltip] = card.children[0].children;
  assert.equal(textOf(title), "Verbrauch heute (Stand jetzt)");
  assert.equal(textOf(info), "i");
  assert.equal(info.dataset.popoverTarget, tooltip.id);
  assert.match(textOf(tooltip), /Ruhe aus deinen Daten ist ein Rest/);
  assert.match(textOf(tooltip), /Offene Kalorien = Tag gesamt, heute Tag inkl. Plan, − Gegessenes/);
  assert.doesNotMatch(textOf(tooltip), /Basis/);
  // #3478: a band shows as the estimate with its low–high span below, spoken as "zwischen … und … kcal".
  const span = (value, low, high) => `${value}${low}–${high}zwischen ${low} und ${high} kcal`;
  const [, bar, parts] = card.children;
  assert.deepEqual(parts.children.map(textOf), ["Ruhe1839", "Schritte & Treppen250", "Sport350", "Verdauung250", `Tag gesamt${span(2689, 2462, 2916)}`]);
  assert.deepEqual([...bar.children].map((part) => part.dataset.part), ["resting", "neat", "sport", "tef"]);
  const hidden = parts.children.at(-1).descendants().filter((node) => node.attributes["aria-hidden"] === "true");
  assert.deepEqual(hidden.map(textOf), ["2462–2916"], "the visible span is read once, in words");
  // The source stands in the info text, not as a line under the rows (athlete decision, #4723).
  assert.equal(card.children.length, 3);
  assert.match(textOf(tooltip), /Quelle: Katch-McArdle · Formeln: Ruhe \+ eigene Aktivität \+ Verdauung/);
  // #3917: today's expected total is its own row directly under "Tag gesamt", for today and when known only.
  const expected = energyUsage({ ...read, expected_total_kcal: 3050 });
  assert.deepEqual(expected.children[2].children.map(textOf).slice(-2), [`Tag gesamt${span(2689, 2462, 2916)}`, "Tag inkl. Plan≈ 3050"]);
  assert.equal(expected.children[2].children.at(-1).className, "energy-expected");
  assert.equal(expected.children[2].children.length, parts.children.length + 1);
  for (const unknown of [{ expected_total_kcal: null }, {}, { expected_total_kcal: 3050, day_partial: false }]) {
    assert.equal(energyUsage({ ...read, ...unknown }).children[2].children.length, parts.children.length, JSON.stringify(unknown));
  }
  // #4591: tomorrow is one collapsed line after it, with its expected total; opened, the day's carbohydrate range;
  // only for today and a known total.
  const ahead = energyTomorrowLine;
  const plan = { expected_total_kcal: 3120, carbs_g: [420, 700] };
  const [line] = ahead(plan);
  assert.equal(line.className, "energy-expected energy-tomorrow");
  const [folded, ...opened] = line.children[0].children;
  assert.equal(line.children[0].tag, "details");
  assert.ok(!line.children[0].open, "collapsed");
  assert.equal(textOf(folded), "Morgen inkl. Plan≈ 3120");
  assert.deepEqual(opened.map(textOf), ["Kohlenhydrate420–700 g"]);
  assert.deepEqual(ahead({ expected_total_kcal: 3120, carbs_g: null })[0].children[0].children.length, 1, "no range: the line only");
  assert.deepEqual([ahead(null).length, ahead({ ...plan, expected_total_kcal: null }).length], [0, 0]);
  // It comes with today's read and shows in its first paint, with no read of its own.
  const withTomorrow = energyUsage({ ...read, expected_total_kcal: 3050, tomorrow: plan }).children[2].children;
  assert.deepEqual(withTomorrow.slice(-2).map((item) => item.className), ["energy-expected", "energy-expected energy-tomorrow"]);
  assert.equal(energyUsage({ ...read, day_partial: false, tomorrow: plan }).children[2].children.length, parts.children.length, "a past day has none");
  // #3917: the notes stand under "Offene Kalorien" (#5069), not in the closed usage block, only past their line.
  const availability = { kcal_per_kg_ffm: 27, days: 6, floor_kcal_per_kg_ffm: 30, below: true };
  const loss = { pct_per_week: 1.3, limit_pct_per_week: 1, fast: true };
  assert.deepEqual(Array.from(energyGuardNotes({ ...read, energy_availability: availability, loss_rate: loss }), textOf), ["Energieverfügbarkeit (7 Tage) 27 kcal/kg FFM · unter 30", "Gewicht fällt 1,3 %/Woche · schneller als 1 %"]);
  assert.equal(energyUsage({ ...read, energy_availability: availability, loss_rate: loss }).children.length, 3, "the usage block holds no note");
  assert.equal(energyGuardNotes({ ...read, energy_availability: { ...availability, kcal_per_kg_ffm: 31, below: false }, loss_rate: { ...loss, pct_per_week: 0.8, fast: false } }).length, 0, "above the line there is no note");
  // The wearable names itself by the read's label (#3323) and has no digestion part.
  const watch = energyUsage({ ...read, outlined: "device", day_partial: false });
  assert.equal(textOf(watch.children[0].children[0]), "Verbrauch");
  assert.deepEqual(watch.children[2].children.map(textOf), ["Ruhe1745", "Schritte & Treppen300", "Sport255", "Verdauung–", "Tag gesamt2300"]);
  assert.match(textOf(watch.children[0].children[2]), /Quelle: Synthetic Watch/);
  // No outlined source, or one without parts: the heading and a short line, no table of sources.
  for (const outlined of [null, "cunningham"]) {
    const empty = energyUsage({ ...read, outlined });
    assert.deepEqual(empty.children.map(textOf).slice(1), ["Noch keine Quelle"]);
  }
  const energyBasisText = (value) => energyInfoItems(value).map(([, text]) => text).join(" · ");
  const note = energyBasisText(read);
  assert.match(note, /24 von 28 Tagen vollständig .* KFA 15 % \(Hautfalten vom 2026-11-04\), fettfreie Masse 68 kg/);
  assert.match(note, /Bänder nominal 95 %, ohne Fehler beim Erfassen des Essens/, "#3187 item 6");
  assert.match(note, /Ruhe aus deinen Daten ist ein Rest/, "#3187 item 8");
  assert.match(energyBasisText({ ...read, basis: { insufficient: "weighins" }, body: null }), /Datenbasis zu gering \(unter 8 Wiegungen\).*Ohne Körperfettwert/);
  // #3255, #3252: NEAT's inputs join the basis behind the one "i", never a line under the card.
  const neat = { days: 27, steps_per_day: 14200, session_steps_per_day: 3100, floors_per_day: 9.5, step_length_m: 0.78, step_length_source: "height" };
  const withNeat = { ...read, basis: { ...read.basis, neat } };
  assert.deepEqual(plain(energyInfoItems(read).map(([what]) => what)), ["Was", "Daten", "Quelle", "Unsicherheit"], "a short list, no activity line without NEAT's inputs");
  assert.deepEqual(plain(energyInfoItems(withNeat).map(([what]) => what)), ["Was", "Daten", "Quelle", "Aktivität", "Unsicherheit"]);
  const [, neatButton, neatInfo] = energyUsage(withNeat).children[0].children;
  assert.match(textOf(neatInfo), /Aktivität: Schritte & Treppen aus 14200 Schritten\/Tag, davon 3100 in Einheiten abgezogen, Schrittlänge 0.78 m \(aus Körpergröße\), 9.5 Etagen ohne Einheiten/);
  assert.equal(neatInfo.children[0].className, "energy-info-list", "the explanation is a list");
  assert.equal(neatButton.dataset.popoverTarget, neatInfo.id);
  // A kcal value is never negative, so a band wider than its value starts at 0.
  const wide = { ...read, rows: [{ ...read.rows[0], total_kcal: 120, total_band_kcal: 300 }] };
  assert.equal(textOf(energyUsage(wide).children[2].children.at(-1)), `Tag gesamt${span(120, 0, 420)}`);
  // #3100: with flagged meals, the clean-window total and the learned correction sit under the
  // 28-day deficit card in Verlauf (#3548); the per-entry bias joins the popover.
  const flagged = { days: 2, unflagged: { total_kcal: 2650, total_band_kcal: 130, end: "2026-10-24" }, corrected: { total_kcal: 2760, total_band_kcal: 160 }, bias_pct: 12, bias_band_pct: 9 };
  const deficit = { days: 28, deficit_kcal: 565, band_kcal: 235, method: "measured", span_days: 28, weight_start_kg: 91.2, weight_end_kg: 89.2, weight_change_kg: -2.0, fat_pct_start: 15.5, fat_pct_end: 14.1, fat_change_kg: -1.6, fat_share_pct: 80, fat_share: { share_pct: 80, prior_pct: 70, measured_pct: 28 }, stored_kcal: -15820, uncertainty: "fat_share", total_kcal: 3800, device_total_kcal: 3100, goal: null };
  const flaggedInfoText = (flags) => textOf(energyDeficitCard({ ...read, fit_scale: { "28d": { deficit } }, flagged: flags }, "28d").children[0].children[2]);
  assert.equal(flaggedInfoText(flagged), "Verbrauch, Ø 28 Tage, ohne geschätzte Tage (bis 24.10.): 2650 kcal (2520–2780) · mit gelernter Korrektur: 2760 kcal (2600–2920)");
  assert.match(flaggedInfoText({ ...flagged, unflagged: null, corrected: null }), /: kein sauberer Zeitraum · /);
  // #3616: a learned bias without the latest total shows "–"; until it is learned the row says so.
  assert.match(flaggedInfoText({ ...flagged, corrected: null }), /mit gelernter Korrektur: –$/);
  assert.match(flaggedInfoText({ ...flagged, corrected: null, bias_pct: null, bias_band_pct: null }), /mit gelernter Korrektur: noch nicht gelernt$/);
  // The diary's day card carries no 28-day row (#3531).
  assert.equal(energyUsage({ ...read, flagged }).children[2].children.length, energyUsage(read).children[2].children.length);
  assert.equal(energyDeficitCard(read, "28d"), null, "no store estimate, no card");
  const [, , flaggedInfo] = energyUsage({ ...read, flagged }).children[0].children;
  assert.match(textOf(flaggedInfo), /Geschätzte Mahlzeiten wirken im Mittel 12 % höher als erfasst \(± 9 %\)$/);
});

test("the usage card names each part, its note and what has no data yet, with the learned term only while it applies (#3703)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const { energyUsage } = extractFunctions(["body-charts.js", "energy.js"], [...ENERGY_CARD_FUNCTIONS], ENERGY_CARD_GLOBALS(h));
  const split = (resting, neat, sport, tef, extra = {}) => ({ resting_kcal: resting, neat_kcal: neat, sport_kcal: sport, tef_kcal: tef, ...extra });
  const usage = (row, read = {}) => energyUsage({ day_partial: true, outlined: row.source, rows: [{ total_kcal: 3000, ...row }], basis: { complete_days: 1, days: 1 }, ...read });
  const lines = (card) => card.children[2].children.map(textOf);
  const cunningham = { source: "cunningham", split: split(1839, 220, 350, 250) };
  assert.deepEqual(lines(usage(cunningham)), ["Ruhe1839", "Schritte & Treppen220", "Sport350", "Verdauung250", "Tag gesamt3000"], "no learned term, no Übriger Alltag row");
  // #3577, #3689: the learned term follows Schritte & Treppen, signed, and is its own bar segment and source line.
  const learned = { ...cunningham, split: split(1839, 220, 350, 250, { learned_kcal: 480 }) };
  const drawn = usage(learned);
  assert.deepEqual(lines(drawn), ["Ruhe1839", "Schritte & Treppen220", "Übriger Alltag+480", "Sport350", "Verdauung250", "Tag gesamt3000"]);
  assert.deepEqual([...drawn.children[1].children].map((part) => part.dataset.part), ["resting", "neat", "learned", "sport", "tef"]);
  assert.equal(drawn.children[1].children[0].style.width, `${(1839 / 3139) * 100}%`);
  assert.match(textOf(drawn.children[0].children[2]), /Quelle: Cunningham mit übrigem Alltag · Formeln/);
  const reduced = usage({ ...cunningham, split: split(1839, 220, 350, 250, { learned_kcal: -106 }) });
  assert.equal(lines(reduced)[2], "Übriger Alltag−106");
  assert.deepEqual([...reduced.children[1].children].map((part) => part.dataset.part), ["resting", "neat", "sport", "tef"], "a reduction has no segment");
  // #3784 review: nor does it shrink the spread, so the drawn segments fill the bar exactly.
  const widths = [...reduced.children[1].children].map((part) => Number.parseFloat(part.style.width));
  assert.ok(Math.abs(widths.reduce((sum, width) => sum + width, 0) - 100) < 1e-9, String(widths));
  // #3723: until a qualified term is taken over, the row counts the provisional estimate and says so.
  const provisional = usage({ ...cunningham, split: split(1839, 220, 350, 250, { learned_kcal: 172, learned_provisional: true }) });
  // "vorläufig" is said in the info text, the row reads like a taken-over one (athlete decision, #4723).
  assert.equal(lines(provisional)[2], "Übriger Alltag+172");
  assert.match(provisional.children[1].attributes["aria-label"], / · Übriger Alltag \+172 · /);
  assert.match(textOf(provisional.children[0].children[2]), /Übriger Alltag: vorläufig, bis ein Wert die Prüfung besteht/);
  // #3530, #3719: Garmin's day summary ends at 12:18; the row shows the number only, the "i" names the time
  // and, behind a later session, also that.
  const info = (card) => textOf(card.children[0].children[2]);
  const device = { source: "device", label: "Garmin Connect", split: split(1745, 610, 765, null) };
  const synced = usage(device, { wellness: { as_of: "12:18", behind: false } });
  assert.equal(lines(synced)[1], "Schritte & Treppen610");
  assert.match(info(synced), /Aktivität: Schritte & Treppen nach dem letzten Garmin-Abruf, Stand 12:18/);
  const waiting = usage({ ...device, pending_parts: ["neat"] }, { wellness: { as_of: "12:18", behind: true } });
  // #4457: the row itself names Garmin's stand while it has no steps yet or lags a session.
  assert.equal(lines(waiting)[1], "Schritte & Treppennoch keine Daten · Stand 12:18");
  assert.match(info(waiting), /Stand 12:18, Garmin hängt hinterher/);
  assert.equal(lines(usage(device, { wellness: { as_of: "12:18", behind: true } }))[1], "Schritte & Treppen610 · Stand 12:18");
  assert.equal(lines(usage({ ...device, pending_parts: ["neat"] }, { wellness: null }))[1], "Schritte & Treppennoch keine Daten");
  // #3784: the bar draws no segment for a part whose row says "noch keine Daten", and spreads only
  // the counted parts; its spoken label still names the pending one.
  const segments = [...waiting.children[1].children];
  assert.deepEqual(segments.map((part) => part.dataset.part), ["resting", "sport"]);
  assert.equal(segments[0].style.width, `${(1745 / (1745 + 765)) * 100}%`);
  assert.match(waiting.children[1].attributes["aria-label"], /Schritte & Treppen noch keine Daten/);
  assert.deepEqual([...synced.children[1].children].map((part) => part.dataset.part), ["resting", "neat", "sport"]);
  assert.equal(lines(usage(device, { wellness: null }))[1], "Schritte & Treppen610");
  assert.doesNotMatch(info(usage(device, { wellness: null })), /Garmin-Abruf/);
  // #3617 item 3, #3719: digestion of kcal without macros is estimated; the "i" says so, the row shows the number.
  const estimated = usage(cunningham, { tef_estimated: true });
  assert.equal(lines(estimated)[3], "Verdauung250");
  assert.match(info(estimated), / · Verdauung geschätzt, wo Mahlzeiten keine Makros haben$/);
  assert.doesNotMatch(info(usage(cunningham)), /Verdauung geschätzt/);
  assert.doesNotMatch(info(usage(device, { tef_estimated: true })), /Verdauung geschätzt/, "Garmin has no digestion part");
  // #3494: today a part whose input has not arrived counts 0 and says so; an unknown part stays "–" (Gitar #3495),
  // a missing digestion reads "nicht erfasst", Garmin has none.
  const early = (source, pending, parts) => ({ source, pending_parts: pending, split: split(1800, ...parts) });
  assert.deepEqual(lines(usage(early("katch_mcardle", ["neat", "sport", "tef"], [0, 0, 0]))).slice(0, 4), ["Ruhe1800", "Schritte & Treppennoch keine Daten", "Sportnoch keine Daten", "Verdauungnoch keine Daten"]);
  assert.deepEqual(lines(usage(early("device", ["neat", "sport"], [null, null, null]))).slice(0, 4), ["Ruhe1800", "Schritte & Treppennoch keine Daten", "Sportnoch keine Daten", "Verdauung–"]);
  assert.deepEqual(lines(usage(early("katch_mcardle", [], [null, null, null]))).slice(0, 4), ["Ruhe1800", "Schritte & Treppen–", "Sport–", "Verdauungnicht erfasst"]);
  // A part still waiting for its data shows only that.
  assert.equal(lines(usage({ ...early("katch_mcardle", ["tef"], [0, 0, 0]), source: "katch_mcardle" }, { tef_estimated: true }))[3], "Verdauungnoch keine Daten");
  // The bar names the same parts for a screen reader.
  assert.equal(drawn.children[1].attributes["aria-label"], "Ruhe 1839 · Schritte & Treppen 220 · Übriger Alltag +480 · Sport 350 · Verdauung 250");
});

test("the learned everyday line offers the check, then names its date (#3577)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const { energyLearnedLine } = extractFunctions(["body-charts.js", "energy.js"], ["ENERGY_LEARNED_FORMULAS", "energyLearnedDeferred", "energyKcalRange", "energyFitSigned", "energyLearnedLine"], {
    h, formatWhole: (v) => String(v), dateLabel: (v) => `am-${v}`, todayIso: () => "2026-11-19", saveLearnedCheck: () => {}, renderDiaryEnergy: () => {},
  });
  const fit = (kcal, band, qualified = true) => ({ kcal, raw_kcal: kcal, band_kcal: band, windows: 4, qualified });
  const offered = energyLearnedLine({ learned_everyday: { katch_mcardle: fit(480, 180), cunningham: fit(330, 180), checked: null } });
  assert.equal(textOf(offered.children[0]), "Übriger Alltag aus 4 FensternKatch-McArdle +480 kcal/Tag (300–660) · Cunningham +330 (150–510)");
  assert.deepEqual([...offered.children[1].children].map((button) => textOf(button)), ["Übernehmen", "Noch nicht"]);
  const checked = energyLearnedLine({ learned_everyday: { katch_mcardle: fit(480, 180), cunningham: null, checked: "2026-11-19" } });
  assert.equal(textOf(checked), "Übriger Alltag übernommen am am-2026-11-19aus 4 Fenstern, wird mit jedem Fenster genauer");
  // #3723: without any estimate the term is not learned yet and counts 0.
  assert.equal(textOf(energyLearnedLine({ learned_everyday: { katch_mcardle: null, cunningham: null, checked: null } })), "Übriger Alltag noch nicht gelernt");
  // #3689: an overshooting formula's term is a reduction, signed.
  const reduced = energyLearnedLine({ learned_everyday: { katch_mcardle: fit(-106, 256), cunningham: null, checked: null } });
  assert.match(textOf(reduced.children[0]), /Katch-McArdle −106 kcal\/Tag \(-362–150\)$/);
  // #3689: until it qualifies it is not offered, also after an earlier check; the row already
  // shows it as "vorläufig" (#3723), so the line has nothing to add.
  for (const checkedOn of [null, "2026-11-19"]) {
    const unready = energyLearnedLine({ learned_everyday: { katch_mcardle: fit(172, 439, false), cunningham: fit(90, 439, false), checked: checkedOn } });
    assert.equal(unready, null);
  }
});

test("a reset drops the energy read in flight, so a pre-save answer is never shown", async () => {
  // Gitar #3180: a reused in-flight read used to write the view from before the skinfold save.
  const answers = [];
  let renders = 0;
  const fns = extractFunctions(["body-charts.js", "energy.js"], ["energyRead", "energyRequest", "energyGeneration", "energyReadDay", "energyDay", "resetEnergy", "loadEnergy"], {
    api: () => new Promise((resolve) => answers.push(resolve)),
    renderBodyAnalysis: () => { renders += 1; }, renderDiaryEnergy: () => { renders += 1; }, renderNutritionFit: () => {},
    state: { data: {} },
    createLoadingState: () => ({}), h: () => ({}),
    document: { querySelector: () => null },
  });
  fns.loadEnergy();
  fns.resetEnergy(); // a skinfold save while the first read waits on the gate
  fns.loadEnergy();
  assert.equal(answers.length, 2, "the reset starts a new read instead of reusing the old one");
  answers[0]({ rows: [], stale: true });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(renders, 0, "the stale answer neither renders nor is kept");
  answers[1]({ rows: [], stale: false });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(renders, 2, "the fresh answer renders the body view and the diary (#3252)");
});

test("a failed skinfold read re-renders the card instead of loading forever", async () => {
  // Gitar #3120: only a successful read used to re-render the body view.
  let renders = 0;
  let reads = 0;
  const fns = extractFunctions(["body-charts.js", "energy.js"], ["skinfoldRead", "skinfoldRequest", "forgetFailedSkinfolds", "loadSkinfolds"], {
    api: () => { reads += 1; return Promise.reject(new Error("offline")); },
    renderBodyAnalysis: () => { renders += 1; },
    state: { data: {} },
  });
  fns.loadSkinfolds();
  fns.loadSkinfolds(); // one read at a time
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(reads, 2, "one retry before the failure (#4455)");
  assert.equal(renders, 1);
  fns.loadSkinfolds(); // the finished request no longer blocks a new read
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(reads, 4);
  // #4455: the failure is kept only for this visit; the next visit of Körper reads again.
  const read = () => require("node:vm").runInContext("skinfoldRead", fns);
  assert.equal(read().failed, true);
  fns.forgetFailedSkinfolds();
  assert.equal(read(), null);
  require("node:vm").runInContext("skinfoldRead = { measurements: [] }", fns);
  fns.forgetFailedSkinfolds();
  assert.equal(JSON.stringify(read()), JSON.stringify({ measurements: [] }), "a successful read is kept");
});


test("12-week body charts show the latest reading of each week and draw a single week as a point", () => {
  const { bodyWeeklyPoints, analysisPlottable } = extractFunctions(["body-charts.js", "energy.js"], ["analysisValidPoint", "analysisPlottable", "analysisWeeklyPoints", "bodyWeeklyPoints"], {
    addDateKey: (key, days) => new Date(Date.parse(key) + days * 86400000).toISOString().slice(0, 10),
  });
  const points = [
    { date: "2026-10-31", value: null },
    { date: "2026-11-02", value: 15.6 },
    { date: "2026-11-04", value: 15.2 },
    { date: "2026-11-06", value: 14.9 },
  ];
  const weeks = bodyWeeklyPoints(points, "2026-10-24", "2026-11-06");
  assert.equal(weeks.length, 2);
  assert.deepEqual([weeks[0].value, weeks[0].weekReadings], [null, 0], "a week without readings stays a gap");
  assert.deepEqual([weeks[1].date, weeks[1].value, weeks[1].weekReadings], ["2026-10-31", 14.9, 3], "the week sits on its start and shows its last reading, not the median 15.2");
  assert.equal(analysisPlottable({ points: weeks, minPoints: 1 }), true, "body charts draw one weekly value");
  assert.equal(analysisPlottable({ points: weeks }), false, "other charts still need two values");
});

test("the coverage line counts the days or weeks that have a value", () => {
  const { analysisCoverageText } = extractFunctions(["body-charts.js", "energy.js"], ["analysisCoverageText"]);
  assert.equal(analysisCoverageText(5, 7, "Tagen"), "Daten für 5 von 7 Tagen vorhanden.");
  assert.equal(analysisCoverageText(3, 12, "Wochen"), "Daten für 3 von 12 Wochen vorhanden.");
});

test("the table behind a chart scrolls in a named region that the keyboard can reach", () => {
  const { makeScrollRegionFocusable } = extractFunctions("shared.js", ["makeScrollRegionFocusable"]);
  const document = fakeDocument();
  const { appendAnalysisTable } = extractFunctions(["body-charts.js", "energy.js"], ["appendAnalysisTable", "analysisTableValue", "ANALYSIS_TABLE_ROWS", "analysisValidPoint", "analysisAxisCaption"], {
    document,
    makeScrollRegionFocusable,
    dateLabel: (date) => date,
    analysisPointValue: (_item, point) => String(point.value),
    analysisReadingDetails: () => "",
  });
  const section = new FakeElement("section");
  appendAnalysisTable(section, "Ruhepuls", [{ label: "Garmin", points: [{ date: "2026-10-10", value: 48 }] }], "bpm");
  const region = section.children[0].children.find((child) => child.className === "analysis-chart-table analysis-series-table");
  assert.deepEqual([region.tabIndex, region.attributes.role, region.attributes["aria-label"]], [0, "region", "Ruhepuls: Einzelwerte"]);
});

// A-03 (#3928): real columns, the newest week first, the last six rows and the rest on request.
test("a weekly table has the columns Woche ab, Wert, Messungen and Quelle, newest first, and opens its older rows on request", () => {
  const { makeScrollRegionFocusable } = extractFunctions("shared.js", ["makeScrollRegionFocusable"]);
  const { appendAnalysisTable } = extractFunctions(["body-charts.js", "energy.js"], ["appendAnalysisTable", "analysisTableValue", "ANALYSIS_TABLE_ROWS", "analysisValidPoint", "analysisAxisCaption"], {
    document: fakeDocument(),
    makeScrollRegionFocusable,
    dateLabel: (date) => date,
    analysisPointValue: (_item, point) => `${point.value} kg`,
    analysisReadingDetails: (point) => (point.count ? ` · ${point.count} Messungen` : "") + (point.observedDate && point.observedDate !== point.date ? ` · letzter Messwert ${point.observedDate}` : ""),
  });
  const dates = ["2026-09-07", "2026-09-14", "2026-09-21", "2026-09-28", "2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"];
  const points = dates.map((date, index) => ({ date, value: 70 + index, count: 3, observedDate: "2026-11-01" }));
  const section = new FakeElement("section");
  appendAnalysisTable(section, "Gewicht", [{ label: "Gewicht", source: "Garmin Connect", cadenceDays: 7, points }], "kg");
  const region = section.children[0].children[1];
  const [, head, body] = region.children[0].children;
  assert.deepEqual(head.children[0].children.map((cell) => cell.textContent), ["Woche ab", "Wert", "Messungen", "Quelle"]);
  const rows = body.children.map((row) => row.children.map((cell) => cell.textContent));
  assert.deepEqual(rows[0], [dates[7], "77 kg", "3", "Garmin Connect"], "the newest week is first, its count and source in their own cells");
  assert.deepEqual(body.children.map((row) => Boolean(row.hidden)), [false, false, false, false, false, false, true, true]);
  const more = region.children[1];
  assert.equal(more.textContent, "Alle 8 Wochen anzeigen");
  more.fire("click");
  assert.ok(body.children.every((row) => !row.hidden));
  assert.equal(body.children[6].children[0].focused, true, "the focus moves to the first row that appeared");
});

test("the element helpers keep values as text and map class, properties, attributes and data", () => {
  const document = { ...fakeDocument(), createElementNS: (namespace, tag) => Object.assign(new FakeElement(tag), { namespace }) };
  const { h, table, svgNode } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode", "table"], { document });
  const plain = h("p", "muted", "<b>", 0, null, false, ["a", h("i")]);
  assert.deepEqual([plain.className, plain.children.length, plain.children[0], plain.children[1]], ["muted", 4, "<b>", "0"]);
  const button = h("button", { type: "button", className: "x", "aria-expanded": "false", dataset: { zone: "z2" }, title: undefined }, "Mehr");
  assert.deepEqual([button.type, button.className, button.attributes["aria-expanded"], button.dataset.zone, button.title], ["button", "x", "false", "z2", ""]);
  const chip = h("span", "status-chip");
  const grid = table(["Tag", "Wert"], [[h("th", { scope: "row" }, "Mo"), chip], ["Di", 0]], { caption: "Werte" });
  const [caption, head, body] = grid.children;
  assert.deepEqual([caption.tag, head.children[0].children.map((cell) => cell.scope), body.children[0].children.map((cell) => cell.tag)], ["caption", ["col", "col"], ["th", "td"]]);
  assert.equal(body.children[0].children[1].children[0], chip, "a non-cell node is wrapped in a td");
  assert.deepEqual(body.children[1].children.map((cell) => cell.children[0]), ["Di", "0"]);
  const label = svgNode("text", { x: 4 }, 0);
  assert.deepEqual([label.namespace, label.attributes.x, label.textContent], ["http://www.w3.org/2000/svg", "4", 0]);
});

// Runs the real weekly aggregations; results are copied out of the sandbox for literal comparison.
const WEEKLY = ["analysisValidPoint", "analysisWeeklyPoints", "bodyWeeklyPoints"];
const weekly = () => extractFunctions("body-charts.js", WEEKLY, {
  addDateKey: (key, days) => new Date(Date.parse(`${key}T12:00:00Z`) + days * 86400000).toISOString().slice(0, 10),
});
const plain = (value) => JSON.parse(JSON.stringify(value));

// Mondays 2026-10-05, 10-12 and 10-19; the third week is cut at 10-21.
const WEEKLY_POINTS = [
  { date: "2026-10-05", value: 1.5 }, { date: "2026-10-07", value: 2.5 }, { date: "2026-10-09", value: null }, { date: "2026-10-11", value: 0.3 },
  { date: "2026-10-14", value: "n/a" },
  { date: "2026-10-19", value: 7 }, { date: "2026-10-21", value: 3 },
];

test("weekly body points keep the last reading with its fields, the reading count and gap weeks", () => {
  const points = [
    { date: "2026-10-05", value: 70.2, observed_at: "2026-10-05T06:00:00Z" }, { date: "2026-10-08", value: 69.8 }, { date: "2026-10-10", value: null },
    { date: "2026-10-20", value: 69.1, observed_at: "2026-10-20T07:00:00Z" },
  ];
  assert.deepEqual(plain(weekly().bodyWeeklyPoints(points, "2026-10-05", "2026-10-21")), [
    { date: "2026-10-05", value: 69.8, weekReadings: 2, observedDate: "2026-10-08" },
    { date: "2026-10-12", value: null, weekReadings: 0 },
    { date: "2026-10-19", value: 69.1, observed_at: "2026-10-20T07:00:00Z", weekReadings: 1, observedDate: "2026-10-20T07:00:00Z" },
  ]);
});

test("a body fat fallback names its source in the info (#3362)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const { energyInfoItems } = extractFunctions(["body-charts.js", "energy.js"], ENERGY_CARD_FUNCTIONS, ENERGY_CARD_GLOBALS(h));
  const energyBasisText = (value) => energyInfoItems(value).map(([, text]) => text).join(" · ");
  const read = {
    rows: [{ source: "katch_mcardle" }], basis: { complete_days: 30, days: 30 }, flagged: null, skinfold_missing: null,
    body: { source: "profile", label: "Profil", date: null, body_fat_pct: 18.5, lean_mass_kg: 61 },
  };
  assert.match(energyBasisText(read), /KFA 18.5 % \(Profil\), fettfreie Masse 61 kg/);
});

test("a diary render with the shown energy read keeps the card and its open popover (#3379)", () => {
  const slot = new FakeElement("div");
  const more = new FakeElement("div");
  let built = 0;
  // The plan row of the day (#5069): a changed plan builds the card again, an unchanged one keeps it.
  let plan = { value: 2580, target: 3400 };
  const context = extractFunctions(["body-charts.js", "energy.js"], ["renderDiaryEnergy"], {
    document: { querySelector: (selector) => (selector === "#nutritionEnergy" ? slot : more) },
    energyDiaryCards: () => { built += 1; return { head: [new FakeElement("section")], more: [new FakeElement("details")] }; },
    energyPlanRow: () => plan,
    energyRead: { rows: [], goal: { goal: "lose" } },
    // The same diary day as the read holds (#3395).
    energyReadDay: "2026-11-17",
    energyDay: () => "2026-11-17",
  });
  context.renderDiaryEnergy();
  const table = slot.children[0];
  const fold = more.children[0];
  context.renderDiaryEnergy();
  assert.equal(built, 1, "the same read is not rebuilt");
  assert.equal(slot.children[0], table, "the table node stays, so an open popover stays open");
  assert.equal(more.children[0], fold, "the blocks stay as they are");
  plan = { value: 3000, target: 3400 };
  context.renderDiaryEnergy();
  assert.equal(built, 2, "a draft taken over changes the row mit Plan");
  plan = null;
  context.renderDiaryEnergy();
  assert.equal(built, 3, "the last draft gone drops the row");
});

test("a body receipt puts the day back on undo and names each push's state (#3403, #4267)", () => {
  let weightRead = { entries: [{ date: "2026-11-15", kg: 80 }] };
  const { weightReceipt, bodyPushTargets, bodyPushText } = extractFunctions(["body-charts.js", "energy.js"], ["bodyReceipt", "weightReceipt", "bodyPushName", "GARMIN_PUSH_STATES", "bodyPushTargets", "bodyPushText"], {
    get weightRead() { return weightRead; },
  });
  // Undo restores the day's earlier entry, or removes a day that had none.
  assert.equal(JSON.stringify(weightReceipt("2026-11-15", "gespeichert").undo), JSON.stringify(["/api/body/weight", { date: "2026-11-15", kg: 80 }]));
  assert.equal(JSON.stringify(weightReceipt("2026-11-14", "gespeichert").undo), JSON.stringify(["/api/body/weight/remove", { date: "2026-11-14", confirmed: true }]));
  const line = (garmin, wahoo, done = "gespeichert") => bodyPushText(bodyPushTargets(garmin, wahoo), done);
  assert.equal(line("running", "running"), "An Garmin und Wahoo senden…");
  assert.equal(line("running", "off"), "An Garmin senden…");
  assert.equal(line("sent", undefined), "✓ In Garmin gespeichert");
  // A removal and an undo say "aktualisiert": the undo may have removed the day at Garmin.
  assert.equal(line("removed", undefined, "gelöscht"), "✓ In Garmin aktualisiert");
  assert.equal(line("removed", undefined, "zurückgenommen"), "✓ In Garmin aktualisiert");
  assert.equal(line("pending", undefined), "Garmin-Sync fehlgeschlagen – wird erneut versucht.");
  assert.equal(line("needs_weight", undefined), "Garmin braucht ein Gewicht am selben Tag.");
  assert.equal(line("off", "pending"), "Wahoo-Sync fehlgeschlagen – wird erneut versucht.");
  // Without a connected push there is no line.
  assert.equal(JSON.stringify(bodyPushTargets("off", "off")), "{}");
  assert.equal(bodyPushText({ garmin: "done", wahoo: "done" }, "gespeichert"), "✓ In Garmin und Wahoo gespeichert");
  assert.equal(bodyPushText({ garmin: "done", wahoo: "failed" }, "gespeichert"), "✓ In Garmin gespeichert · Wahoo-Sync fehlgeschlagen – wird erneut versucht.");
  assert.equal(bodyPushText({ wahoo: "refused" }, "gespeichert"), "Wahoo-Sync fehlgeschlagen.");
  assert.equal(bodyPushText({ wahoo: "scope" }, "gespeichert"), "Wahoo: Berechtigung fehlt – Wahoo neu verbinden.");
});

test("a followed body push ends with its outcome, never on an older status, and neutral after two minutes (#4267)", () => {
  const toasts = [];
  const toastNode = { classList: { contains: () => true, add(name) { toastNode.added = name; } } };
  const clock = { now: 1000 };
  const fns = extractFunctions(["body-charts.js", "energy.js"], ["bodyPushName", "GARMIN_PUSH_STATES", "WAHOO_PUSH_STATES", "bodyPushFollows", "bodyPushText", "bodyPushFailed", "renderBodyPushLine", "settleBodyPush", "followBodyPush"], {
    document: { querySelector: () => toastNode },
    toast: (text, error) => toasts.push([text, error]),
    h: () => ({}),
    Date: { now: () => clock.now },
  });
  const line = () => ({ isConnected: true, classList: { toggle() {}, remove() {} }, text: "", replaceChildren(...nodes) { this.text = nodes.filter((node) => typeof node === "string").join(""); } });
  const follow = (targets, until = 2000) => ({ day: "2026-11-15", targets, done: "gespeichert", line: line(), since: 1000, until });
  // The script's own binding, filled as showBodyReceipt does.
  const set = (...follows) => { fns.nextFollows = follows; require("node:vm").runInContext("bodyPushFollows = nextFollows;", fns); };
  const day = "2026-11-15";
  let current = follow({ garmin: "running", wahoo: "running" });
  set(current);
  assert.equal(fns.followBodyPush({ garmin: { running: [day], outcomes: {}, pending: [] }, wahoo: { running: true } }, 1000), true);
  // A status asked for before the save settles nothing, even one that shows nothing running.
  assert.equal(fns.followBodyPush({ garmin: { running: [], outcomes: {}, pending: [] }, wahoo: { running: false } }, 999), true);
  assert.equal(fns.followBodyPush(undefined, 1000), true, "a status without body_push settles nothing");
  // A push that stopped takes its day's outcome: a missing weight is no success, a refused Wahoo write is final.
  assert.equal(fns.followBodyPush({ garmin: { running: [], outcomes: { [day]: "needs_weight" }, pending: [] }, wahoo: { running: false, pending: false, outcome: "http_4xx" } }, 1000), false);
  assert.equal(current.line.text, "Garmin braucht ein Gewicht am selben Tag. · Wahoo-Sync fehlgeschlagen.");
  assert.equal(toastNode.added, "error");
  // A missing write scope waits pending, but asks for a reconnect, not a retry (Gitar on #4296).
  current = follow({ wahoo: "running" });
  set(current);
  fns.followBodyPush({ wahoo: { running: false, pending: true, outcome: "scope_missing" } }, 1000);
  assert.equal(current.line.text, "Wahoo: Berechtigung fehlt – Wahoo neu verbinden.");
  // After a restart no outcome is known: still pending reads failed.
  current = follow({ garmin: "running" });
  set(current);
  fns.followBodyPush({ garmin: { running: [], outcomes: {}, pending: [day] } }, 1000);
  assert.equal(current.line.text, "Garmin-Sync fehlgeschlagen – wird erneut versucht.");
  // Two followed saves are both settled.
  const first = follow({ garmin: "running" });
  const second = { ...follow({ wahoo: "running" }), day: "2026-11-14" };
  set(first, second);
  assert.equal(fns.followBodyPush({ garmin: { running: [], outcomes: { [day]: "sent" }, pending: [] }, wahoo: { running: false, pending: false, outcome: "sent" } }, 1000), false);
  assert.deepEqual([first.line.text, second.line.text], ["✓ In Garmin gespeichert", "✓ In Wahoo gespeichert"]);
  // Still running after two minutes: neutral, never failed, and the poll slows down again.
  current = follow({ garmin: "running" }, 500);
  set(current);
  assert.equal(fns.followBodyPush({ garmin: { running: [day], outcomes: {}, pending: [] } }, 1000), false);
  assert.equal(current.line.text, "Wird im Hintergrund weiter übertragen.");
  // A closed toast gets the end in a second one.
  current = follow({ garmin: "running" });
  current.line.isConnected = false;
  set(current);
  assert.equal(fns.followBodyPush({ garmin: { running: [], outcomes: { [day]: "pending" }, pending: [day] } }, 1000), false);
  assert.deepEqual(toasts.at(-1), ["Garmin-Sync fehlgeschlagen – wird erneut versucht.", true]);
});

const FIT_FUNCTIONS = ["ANALYSIS_PERIODS", "analysisPeriod", "verlaufPeriod", "verlaufHead", "FIT_SOURCE_NAMES", "FIT_COLORS", "deficitDay", "energyKcalRange", "energyKcalSpan", "energyFitSources", "energyFitSigned", "energyFitSpan", "energyFitVerdict", "energyFitDomain", "energyFitMark", "energyFitLane", "energyFitAxis", "energyFitOwnRow", "energyFitLabel", "energyFitSourceRow", "energyFitLegend", "energyFitNoteText", "energyFitScale"];

test("the fit scale names the own value, sorts the sources nearest first and signs their distance (#3397)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const { energyFitScale } = extractFunctions(["body-charts.js", "energy.js"], [...FIT_FUNCTIONS], {
    h, formatWhole: (v) => String(v), nutritionHistoryPeriod: "28d",
  });
  const scale = {
    days: 91, own_days: 91, own_kcal: 2726, own_band_kcal: 454, weeks: 13, weeks_with_data: 3, span_start: "2026-08-21", span_end: "2026-11-13",
    sources: [
      { source: "katch_mcardle", total_kcal: 3768 },
      { source: "cunningham", total_kcal: 3930 },
      { source: "device", label: "Garmin Connect", total_kcal: 3157 },
    ],
  };
  const card = energyFitScale({ best: null, outlined: "device", fit_scale: { "91d": scale } }, "91d");
  const [head, verdict, , list, note] = card.children;
  // The shared title row: the title left, the period right (#3704).
  assert.equal(textOf(head), "Welche Quelle trifft dein Gewicht?3 Monate");
  // Not yet distinguishable: the outlined source is named, with its signed distance, and not called
  // certain; the sentence names the weigh-ins' span the sources average over (#3613).
  assert.equal(textOf(verdict), "Vom 21.08. bis 13.11. verbrauchst du rund 2726 kcal am Tag. Am besten bisher: Garmin Connect (+431) – noch nicht sicher.");
  const rows = list.children;
  assert.deepEqual(rows.map((row) => row.dataset.fitSource), ["own", "device", "katch_mcardle", "cunningham"]);
  // #3478: the own value carries its band as the low–high span, with a spoken form.
  // #3704: the row's label left, its lane in the middle and its value right.
  assert.deepEqual(rows.map((row) => row.children.length), [3, 3, 3, 3]);
  assert.deepEqual(rows.map((row) => textOf(row.children[2])), ["27262272–3180zwischen 2272 und 3180 kcal", "3157 (+431)", "3768 (+1042)", "3930 (+1204)"]);
  // +431 lies inside the ±454 band, the formulas outside.
  assert.deepEqual(rows.slice(1).map((row) => row.dataset.inside), ["true", "false", "false"]);
  assert.equal(textOf(note), "kcal pro Tag, Ø 3 Monate. Grünes Band: so genau kennt die App deinen echten Verbrauch – liegt eine Quelle darin, trifft sie. 3 von 13 Wochen mit Daten.");
  // Distinguishable by the 12-week rule: the nearest is named as fitting, with "mehr"/"weniger".
  const sure = energyFitScale({ best: "device", outlined: "device", fit_scale: { "91d": { ...scale, sources: [{ source: "device", label: "Garmin Connect", total_kcal: 2600 }] } } }, "91d");
  assert.equal(textOf(sure.children[1]), "Vom 21.08. bis 13.11. verbrauchst du rund 2726 kcal am Tag. Am besten trifft Garmin Connect dein Gewicht, mit 126 kcal weniger.");
  // One rule (#3613): the sentence names the outlined source even where another dot lies nearer.
  const outlined = energyFitScale({ best: null, outlined: "katch_mcardle", fit_scale: { "91d": scale } }, "91d");
  assert.match(textOf(outlined.children[1]), / Am besten bisher: Katch-McArdle \(\+1042\) – noch nicht sicher\.$/);
  // 4 weeks: without the weigh-ins' span the sentence names the period.
  const short = energyFitScale({ best: null, outlined: "device", fit_scale: { "28d": { ...scale, days: 28, own_days: 28, weeks: 4, weeks_with_data: 1, span_start: null, span_end: null } } }, "28d");
  assert.match(textOf(short.children[1]), /^In den letzten 4 Wochen verbrauchst du rund 2726 kcal.* Am besten bisher: Garmin Connect \(\+431\)/);
  assert.match(textOf(short.children.at(-1)), /^kcal pro Tag, Ø 4 Wochen\. .* 1 von 4 Wochen mit Daten\.$/);
  const half = energyFitScale({ best: null, outlined: "device", fit_scale: { "182d": { ...scale, days: 182, own_days: 182, weeks: 26, span_start: null, span_end: null } } }, "182d");
  assert.match(textOf(half.children[1]), /^In den letzten 6 Monaten verbrauchst du rund 2726 kcal/);
  // Without an own estimate the sources still show, unsigned, with no sentence that denies them and no green band
  // in the note (#3930); the sentence stands only where nothing is drawn.
  const none = energyFitScale({ best: null, fit_scale: { "91d": { ...scale, own_kcal: null, own_band_kcal: null } } }, "91d");
  assert.doesNotMatch(textOf(none), /Für einen Vergleich fehlen/);
  assert.doesNotMatch(textOf(none.children.at(-1)), /Grünes Band/);
  assert.deepEqual(none.children[2].children.map((row) => textOf(row.children[2])), ["3157", "3768", "3930"]);
  const empty = energyFitScale({ best: null, fit_scale: { "91d": { ...scale, own_kcal: null, own_band_kcal: null, sources: [] } } }, "91d");
  assert.equal(textOf(empty.children[1]), "Für einen Vergleich fehlen noch genug vollständig erfasste Tage und Wiegungen.");
  // #3723: a formula row with a learned everyday adds "mit Alltag ≈", ranked and signed on the raw
  // total; the legend says "vorläufig" until every shown term qualifies.
  const withLearned = (qualified) => ({ ...scale, sources: [{ source: "katch_mcardle", total_kcal: 3768, learned_total_kcal: 3948, learned_qualified: qualified }, ...scale.sources.slice(1)] });
  const learned = energyFitScale({ best: null, outlined: "device", fit_scale: { "91d": withLearned(false) } }, "91d");
  const learnedRows = learned.children[3].children;
  assert.deepEqual(learnedRows.map((row) => row.dataset.fitSource), ["own", "device", "katch_mcardle", "cunningham"]);
  assert.equal(textOf(learnedRows[2].children[2]), "3768 (+1042)mit Alltag ≈ 3948 (+1222)");
  assert.equal(textOf(learned.children[4]), "Formel alleinmit Alltag");
  assert.match(textOf(learned.children[5]), /„Mit Alltag“ ist vorläufig, bis jeder Wert die Prüfung besteht\./);
  const qualified = energyFitScale({ best: null, outlined: "device", fit_scale: { "91d": withLearned(true) } }, "91d");
  assert.equal(textOf(qualified.children[4]), "Formel alleinmit Alltag");
  assert.doesNotMatch(textOf(qualified.children[5]), /vorläufig/);
  // A term of 0 keeps the line but draws no ring over the dot (review on #3723).
  const marks = (row) => row.children[1].children.map((node) => node.className);
  assert.deepEqual(marks(learnedRows[2]), ["energy-fit-band is-faint", "energy-fit-link", "energy-fit-point", "energy-fit-learned"]);
  const zero = energyFitScale({ best: null, outlined: "device", fit_scale: { "91d": { ...scale, sources: [{ source: "katch_mcardle", total_kcal: 3768, learned_total_kcal: 3768, learned_qualified: false }, ...scale.sources.slice(1)] } } }, "91d");
  const zeroRow = zero.children[3].children[2];
  assert.deepEqual(marks(zeroRow), ["energy-fit-band is-faint", "energy-fit-point"]);
  assert.equal(textOf(zeroRow.children[2]), "3768 (+1042)mit Alltag ≈ 3768 (+1042)");
});

test("the Verlauf sentence names the server's outlined source, in every period (#3613)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const { energyFitScale } = extractFunctions(["body-charts.js", "energy.js"], [...FIT_FUNCTIONS], {
    h, formatWhole: (v) => String(v), nutritionHistoryPeriod: "28d",
  });
  // The rows' mean errors would rank Garmin first; the server's one rule names Cunningham.
  const rows = [{ source: "katch_mcardle", mean_error_kcal: 300 }, { source: "cunningham", mean_error_kcal: 250 }, { source: "device", mean_error_kcal: 100 }, { source: "own", mean_error_kcal: 0 }];
  const scale = (days, own) => ({ days, own_days: own, own_kcal: 2700, own_band_kcal: 300, weeks: days / 7, weeks_with_data: 2, span_start: null, span_end: null,
    sources: [{ source: "katch_mcardle", total_kcal: 2690 }, { source: "cunningham", total_kcal: 2900 }, { source: "device", label: "Garmin Connect", total_kcal: 2710 }] });
  for (const best of [null, "cunningham"]) {
    const read = { best, outlined: "cunningham", rows, fit_scale: { "28d": scale(28, 28), "91d": scale(91, 91), "182d": scale(182, 182) } };
    for (const key of ["28d", "91d", "182d"]) {
      const named = energyFitScale(read, key).children[1].children.find((node) => node?.tagName === "B" && textOf(node) !== "2700 kcal am Tag");
      assert.equal(textOf(named), "Cunningham");
    }
  }
});

test("one merged body series names each day's source in the overview and the table (#3464)", () => {
  const { bodyOverviewReading } = extractFunctions(["body-charts.js", "energy.js"], ["bodySourceShown", "bodyOverviewLatest", "bodyFoldFat", "bodyOverviewReading"], {
    isPreferredSource: (item, preferred) => item.source_provider === preferred,
    analysisValidPoint: (p) => p.value != null, dateLabel: (v) => v,
    skinfoldRead: { measurements: [] }, bodyEntryPreview: {},
  });
  const merged = (points) => ({ preferred_providers: { weight_kg: "garmin", body_fat_pct: "garmin" }, windows: { "14d": { start: "2026-11-01", end: "2026-11-17", metrics: {
    weight_kg: [{ source: "Garmin Connect", source_provider: "garmin", points }],
    body_fat_pct: [{ source: "Garmin Connect", source_provider: "garmin", points }],
  } } } });
  const preferred = { weight_kg: "garmin", body_fat_pct: "garmin" };
  const entered = merged([{ date: "2026-11-16", value: 80, source_label: "Garmin" }, { date: "2026-11-17", value: 79.5, source_label: "eingetragen" }]);
  assert.equal(JSON.stringify(bodyOverviewReading("weight_kg", entered, preferred)), JSON.stringify({ value: 79.5, date: "2026-11-17", note: "Eingetragen · 2026-11-17" }));
  const garmin = merged([{ date: "2026-11-17", value: 80, source_label: "Garmin" }]);
  assert.equal(bodyOverviewReading("weight_kg", garmin, preferred).note, "Garmin Connect · 2026-11-17");
  // KFA reads only the athlete's own days, also out of the merged series.
  assert.equal(bodyOverviewReading("body_fat_pct", entered, preferred).value, 79.5);
  // Without an own day the device value in use is shown with its source (#3930).
  const device = bodyOverviewReading("body_fat_pct", garmin, preferred);
  assert.deepEqual([device.value, device.note, device.device], [80, "Garmin Connect · 2026-11-17", true]);
  // #3569: a profile body fat is the athlete's own skinfold and says so.
  const fold = merged([{ date: "2026-11-16", value: 14, source_label: "Garmin" }, { date: "2026-11-17", value: 13.5, source_label: "Hautfalten" }]);
  assert.equal(JSON.stringify(bodyOverviewReading("body_fat_pct", fold, preferred)), JSON.stringify({ value: 13.5, date: "2026-11-17", note: "Eingetragen (Hautfalten) · 2026-11-17" }));
  // #4455: the KFA is the series' newest skinfold day, which now carries the measurements,
  // not an older profile value.
  const failed = extractFunctions(["body-charts.js", "energy.js"], ["bodySourceShown", "bodyOverviewLatest", "bodyFoldFat", "bodyOverviewReading"], {
    isPreferredSource: (item, wanted) => item.source_provider === wanted,
    analysisValidPoint: (p) => p.value != null, dateLabel: (v) => v,
    skinfoldRead: { measurements: [] }, bodyEntryPreview: {},
  });
  const measured = merged([{ date: "2026-11-13", value: 14.3, source_label: "Hautfalten" }, { date: "2026-11-16", value: 12, source_label: "Hautfalten" }]);
  assert.equal(JSON.stringify(failed.bodyOverviewReading("body_fat_pct", measured, preferred)), JSON.stringify({ value: 12, date: "2026-11-16", note: "Eingetragen (Hautfalten) · 2026-11-16" }));
});

test("one period table serves every Körper and Ernährung selector (#3839)", () => {
  const { ANALYSIS_PERIODS, analysisPeriod, analysisPeriodWeekly } = extractFunctions(["body-charts.js", "energy.js"], ["ANALYSIS_PERIODS", "analysisPeriod", "analysisPeriodWeekly"], {});
  assert.equal(JSON.stringify(ANALYSIS_PERIODS.map((item) => [item.key, item.days, item.label])), JSON.stringify([["28d", 28, "4 Wochen"], ["91d", 91, "3 Monate"], ["182d", 182, "6 Monate"], ["365d", 365, "12 Monate"]]));
  // 4 Wochen draw days, every longer period calendar weeks of 4, 13, 26 and 52.
  assert.equal(JSON.stringify(ANALYSIS_PERIODS.map((item) => [analysisPeriodWeekly(item.key), item.weeks])), JSON.stringify([[false, 4], [true, 13], [true, 26], [true, 52]]));
  assert.equal(analysisPeriod("unknown").key, "28d");
});

// #4946: under Sport one indented row per session; their kcal add up to the Sport row.
test("the usage card lists each session under Sport, none for a day without one or for Garmin's own row", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const { energyUsage } = extractFunctions(["body-charts.js", "energy.js"], ENERGY_CARD_FUNCTIONS, ENERGY_CARD_GLOBALS(h));
  const split = { resting_kcal: 1850, neat_kcal: 420, sport_kcal: 293, tef_kcal: 210 };
  const read = {
    outlined: "own", day_partial: false, basis: { days: 28, complete_days: 24, insufficient: null }, body: { source: "skinfold" },
    rows: [
      { source: "own", split, total_kcal: 2773, total_band_kcal: 150 },
      { source: "device", label: "Synthetic Watch", split: { ...split, sport_kcal: 255 }, total_kcal: 2735 },
    ],
    day_sports: [
      { sport: "strength", label: "Krafttraining", start: "07:10", duration_min: 45, kcal: 120, method: "met" },
      { sport: "run", label: "Laufen", start: "18:00", duration_min: 60, kcal: 173, method: "minetti" },
      { sport: "swim", label: "Schwimmen", start: null, duration_min: null, kcal: null, method: "unknown" },
    ],
  };
  const list = (card) => card.children[2];
  const items = list(energyUsage(read)).children;
  assert.deepEqual(items.map(textOf).slice(2, 7), ["Sport293", "Krafttraining 07:10 · 45 min120", "Laufen 18:00 · 60 min173", "Schwimmen–", "Verdauung210"]);
  assert.deepEqual(items.slice(3, 6).map((item) => item.className), ["energy-session", "energy-session", "energy-session"]);
  assert.equal(120 + 173, split.sport_kcal);
  assert.equal(list(energyUsage({ ...read, day_sports: [] })).children.length, 5, "a day without a session has no sub-rows");
  assert.equal(list(energyUsage({ ...read, outlined: "device" })).children.length, 5, "Garmin's Sport is its own value, not the sum of the sessions");
});

test("Offene Kalorien say bis jetzt only with the same day's drafts and a known total and target (#5069, #5085)", () => {
  const rowOf = (day, read = { day: "2026-12-15" }) => extractFunctions(["body-charts.js", "energy.js"], ["energyPlanRow", "energyPlanGoal"], { nutritionShownDay: day, h: () => ({}), formatWhole: String }).energyPlanRow(read);
  const day = (kcal, extra = {}) => ({ date: "2026-12-15", drafts: [{ id: "d1" }], plan: { against_targets: { kcal }, eaten: { kcal: 1400 }, proposed: { kcal: 1180 } }, ...extra });
  assert.equal(rowOf(day({ value: 2580, target: 3400 })), true);
  assert.equal(rowOf(day({ value: 2580, target: 3400 }), { day: "2026-12-14" }), false, "another day's read");
  assert.equal(rowOf(day({ value: 2580, target: 3400 }, { drafts: [] })), false, "no draft, no plan");
  assert.equal(rowOf(day({ value: null, target: 3400 })), false, "an unknown total");
  assert.equal(rowOf(day({ value: 2580, target: null })), false, "no target");
  assert.equal(rowOf(null), false);
});

test("a diary block is closed first and keeps the athlete's choice per block on the device (#5069)", () => {
  const stored = new Map();
  const localStorage = { getItem: (key) => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, value) };
  const { diaryFold } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode", "DIARY_FOLD_STORE", "diaryFolds", "diaryFold"], { document: fakeDocument(), localStorage });
  const groups = diaryFold("groups", "Lebensmittelgruppen", null, "Inhalt");
  assert.equal(groups.open, false, "closed by default");
  assert.equal(textOf(groups.children[0]), "Lebensmittelgruppen");
  const usage = diaryFold("energyUsage", "Energieverbrauch", "Tag gesamt 2.214 kcal", "Inhalt");
  assert.equal(textOf(usage.children[0]), "EnergieverbrauchTag gesamt 2.214 kcal", "closed, the key value stays visible");
  groups.open = true;
  groups.fire("toggle");
  assert.equal(diaryFold("groups", "Lebensmittelgruppen", null).open, true, "opened stays opened on the next visit");
  assert.equal(diaryFold("energyUsage", "Energieverbrauch", null).open, false, "each block has its own state");
  groups.open = false;
  groups.fire("toggle");
  assert.equal(diaryFold("groups", "Lebensmittelgruppen", null).open, false);
  // Blocked storage never breaks the diary.
  const blocked = extractFunctions("components.js", ["h", "SVG_NS", "svgNode", "DIARY_FOLD_STORE", "diaryFolds", "diaryFold"], { document: fakeDocument(), localStorage: { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } } });
  const fold = blocked.diaryFold("groups", "Lebensmittelgruppen", null);
  fold.open = true;
  fold.fire("toggle");
  assert.equal(fold.open, true);
});
