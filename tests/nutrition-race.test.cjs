const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, fakeDocument, textOf } = require("./frontend-harness.cjs");

// #4913: the race week card on top of the diary and the plan editor's payload.
function raceContext() {
  const document = fakeDocument();
  const { verlaufHead } = extractFunctions("energy.js", ["verlaufHead"], { document });
  const context = extractFunctions("nutrition.js", ["nutritionHourMinute", "nutritionNumber", "NUTRITION_FUELLING_SCALE_G", "nutritionFuellingTrack"], { document, verlaufHead });
  extractFunctions("nutrition-tolerance.js", ["NUTRITION_TOLERANCE_MARKS"], context);
  extractFunctions("nutrition-race.js", [
    "NUTRITION_RACE_FOODS_SHOWN", "NUTRITION_RACE_BASE_KEYS", "nutritionRaceBases", "nutritionRaceRead", "nutritionRaceDay", "nutritionRaceGrams", "nutritionRaceLoadingRow", "nutritionRaceMealWindow",
    "nutritionRaceMealRow", "nutritionRaceFoods", "nutritionRaceNote", "nutritionRaceCaffeine", "nutritionRacePlanSection", "nutritionRaceCard", "nutritionRacePointer", "drawNutritionRace", "nutritionRaceHourMinute", "nutritionRaceDuration", "nutritionRaceItem", "nutritionRacePayload",
  ], context);
  return { context, document };
}

const HIGH = { step: "high", low_g: 60, high_g: 120, established_max_g: 90 };
const READ = {
  race: { date: "2027-04-25", name: "Hannover-Marathon", from_calendar: true },
  weight_kg: 70,
  loading: [
    { date: "2027-04-23", g_per_kg: [10, 12], target_g: [700, 840], carbs_g: 520, entries: 2, entries_without_carbs: 0, fiber_g: 18, fat_g: 45 },
    { date: "2027-04-24", g_per_kg: [10, 12], target_g: [700, 840], carbs_g: null, entries: 0, entries_without_carbs: 0, fiber_g: null, fat_g: null },
  ],
  loading_foods: ["Reis", "Nudeln", "Brot", "Banane", "Haferflocken", "Müsli"].map((name, index) => ({ name, carbs_g: 70 - index, fiber_g: index, carbs_per_fiber_g: index ? 70 - index : null })),
  pre_race_meal: { g_per_kg: [1, 4], hours_before: [4, 1], target_g: [70, 280], carbs_g: null, entries: 0, entries_without_carbs: 0 },
  plan: {
    race_date: "2027-04-25", race_name: "Hannover-Marathon", start_time: "09:30", duration_s: 12600, target_carbs_g_per_h: null,
    items: [{ minute: -15, product: "Gel Orange", carbs_g: 25 }, { minute: 30, product: "Gel Orange", carbs_g: 40, volume_ml: 150 }],
  },
  plan_g_per_h: 63,
  advised: HIGH,
  rehearsal: { status: "rehearsed", best_g_per_h: 66, best_date: "2027-04-06", best_tolerance: "good", needed_g_per_h: 56.7 },
};

function card(read) {
  const { context, document } = raceContext();
  context.drawNutritionRace(read);
  return document.querySelector("#nutritionRace").children[0];
}

test("the diary shows one line in race week that opens the Verpflegung tab, and none without a race (#4984)", () => {
  const { context, document } = raceContext();
  context.drawNutritionRace(READ);
  const [pointer] = document.querySelector("#nutritionRacePointer").children;
  assert.equal(textOf(pointer), "Rennwoche: Hannover-Marathon→");
  assert.equal(pointer.href, "#nutrition/fuelling");
  context.drawNutritionRace({ ...READ, race: null });
  assert.equal(document.querySelector("#nutritionRacePointer").children.length, 0);
});

test("the race week card shows both loading days, the morning meal, the best foods and the plan", () => {
  const section = card(READ);
  const [head, first, second, foods, meal, plan] = section.children;
  assert.equal(textOf(head), "Rennwoche: Hannover-MarathonSo 25.04. · 09:30 · 3:30 h");
  assert.equal(textOf(first.children[0]), "Fr 23.04 · Laden520 g");
  assert.equal(textOf(first.children[2]), "Ziel 700–840 g (10–12 g/kg bei 70 kg) · Ballaststoffe 18 g · Fett 45 g");
  // The logged part ends before the dashed band starts; nothing logged is "–", never 0, with the band alone.
  const [bar, band] = first.children[1].children;
  assert.ok(parseFloat(bar.style.width) < parseFloat(band.style.left));
  assert.equal(textOf(second.children[0]), "Sa 24.04 · Laden–");
  assert.equal(textOf(second.children[2]), "Ziel 700–840 g (10–12 g/kg bei 70 kg) · noch nichts eingetragen");
  assert.deepEqual(second.children[1].children.map((node) => node.className), ["nutrition-fuelling-band"]);
  assert.equal(textOf(meal.children[0]), "So 25.04 · Frühstück 05:30–08:30–");
  assert.equal(textOf(meal.children[1]), "Ziel 70–280 g (1–4 g/kg, 1–4 h vor dem Start)");
  // The read holds 10 foods; the card shows the first 5.
  assert.equal(foods.children.length, 1 + 5);
  assert.equal(textOf(foods.children[0]), "Gut zum Laden");
  assert.equal(textOf(foods.children[1]), "Reis · 70 g KH / 0 g Ballaststoffe");
  const [planHead, table, note] = plan.children;
  assert.equal(textOf(planHead.children[0]), "Verpflegungsplan · 63 g/h");
  assert.deepEqual(table.children[1].children.map((row) => row.children.map(textOf)), [["−15", "Gel Orange", "25", "–"], ["30", "Gel Orange", "40", "150"]]);
  assert.equal(textOf(note), "Ziel ab 2,5 h: 60–120 g/h · Erprobt: Lauf 06.04 mit 66 g/h · gut vertragen");
});

test("the plan line names the advised step, a rate above 90 g/h and the rehearsal; unknown shows nothing invented", () => {
  const { context } = raceContext();
  const note = (extra) => context.nutritionRaceNote({ ...READ, ...extra });
  assert.equal(note({ plan_g_per_h: 90 }), "Ziel ab 2,5 h: 60–120 g/h · Erprobt: Lauf 06.04 mit 66 g/h · gut vertragen");
  assert.equal(note({ plan_g_per_h: 100 }), "Ziel ab 2,5 h: 60–120 g/h · noch nicht gesichert · Erprobt: Lauf 06.04 mit 66 g/h · gut vertragen");
  // A best run without a mark, or marked other than "gut vertragen", does not rehearse and says so (#4925).
  const moderate = { step: "moderate", low_g: 30, high_g: 60, established_max_g: 90 };
  assert.equal(note({ advised: moderate, rehearsal: { status: "not_rehearsed", best_g_per_h: 38 } }), "Ziel bis 2,5 h: 30–60 g/h · Noch nicht erprobt · bisher höchstens 38 g/h · Magen noch nicht eingetragen");
  assert.equal(note({ advised: moderate, rehearsal: { status: "not_rehearsed", best_g_per_h: 38, best_tolerance: "mild" } }), "Ziel bis 2,5 h: 30–60 g/h · Noch nicht erprobt · bisher höchstens 38 g/h · leichte Probleme");
  assert.equal(note({ advised: moderate, rehearsal: { status: "not_rehearsed", best_g_per_h: 38, best_tolerance: "stopped" } }), "Ziel bis 2,5 h: 30–60 g/h · Noch nicht erprobt · bisher höchstens 38 g/h · Verpflegung abgebrochen");
  assert.equal(note({ rehearsal: { status: "not_rehearsed", best_g_per_h: null } }), "Ziel ab 2,5 h: 60–120 g/h · Noch nicht erprobt");
  assert.equal(note({ advised: null, plan_g_per_h: null, rehearsal: { status: "no_target", best_g_per_h: 40 } }), "");
  assert.equal(note({ advised: { step: "mouth_rinse", low_g: null, high_g: null }, rehearsal: { status: "no_target" } }), "");
});

test("a race without a stored plan offers to create one; an unknown weight or start shows no invented number", () => {
  const section = card({ ...READ, weight_kg: null, loading: READ.loading.map((day) => ({ ...day, target_g: null })), pre_race_meal: { ...READ.pre_race_meal, target_g: null }, loading_foods: [], plan: null, plan_g_per_h: null, advised: null, rehearsal: { status: "no_target" } });
  const [head, first, second, meal, plan] = section.children;
  assert.equal(textOf(head), "Rennwoche: Hannover-MarathonSo 25.04.");
  assert.equal(textOf(first.children[2]), "Ziel 10–12 g/kg · Ballaststoffe 18 g · Fett 45 g");
  assert.equal(second.children[1].children.length, 0, "no band without a weight");
  assert.equal(textOf(meal.children[0]), "So 25.04 · Frühstück–");
  assert.equal(textOf(meal.children[1]), "Ziel 1–4 g/kg, 1–4 h vor dem Start");
  const [planHead, ...rest] = plan.children;
  assert.equal(textOf(planHead.children[0]), "Verpflegungsplan");
  assert.equal(textOf(planHead.children[1]), "Plan anlegen");
  assert.equal(rest.length, 0, "no table and no line without a plan");
});

// #4930: the caffeine of the plan's products under the plan, with the reference; unknown steps are named, never 0.
const CAFFEINE = {
  steps: [{ minute: -60, product: "Gel", mg: 100 }, { minute: 90, product: "Riegel", mg: null }, { minute: 165, product: "Gel", mg: 110 }, { minute: 170, product: "Iso", mg: 0 }],
  total_mg: 210, unknown_steps: 1, mg_per_kg: 3, above_max: false,
  reference: { pre_mg_per_kg: 3, pre_minutes_before: 60, late_mg_per_kg: [1, 2], max_mg_per_kg: 6, efsa_single_mg: 200, efsa_day_mg: 400 },
};

test("the plan shows its caffeine with each intake and the reference line", () => {
  const { context } = raceContext();
  const lines = (caffeine) => Array.from(context.nutritionRaceCaffeine(caffeine), textOf);
  assert.deepEqual(lines({ ...CAFFEINE, unknown_steps: 0 }), [
    "Koffein: 210 mg (3,0 mg/kg) · −60 min 100 mg · 165 min 110 mg",
    "Richtwert: 3 mg/kg etwa 60 min vor dem Start, ab 2 h spät 1–2 mg/kg; EFSA: höchstens 200 mg auf einmal, 400 mg am Tag",
  ]);
  // Unknown steps make the total a minimum; above 6 mg/kg is said; a short race has no late dose.
  const [line, reference] = lines({ ...CAFFEINE, unknown_steps: 2, mg_per_kg: 6.5, above_max: true, reference: { ...CAFFEINE.reference, late_mg_per_kg: null } });
  assert.equal(line, "Koffein: mindestens 210 mg (6,5 mg/kg, 2 Schritte unbekannt) · −60 min 100 mg · 165 min 110 mg · über 6 mg/kg");
  assert.equal(reference, "Richtwert: 3 mg/kg etwa 60 min vor dem Start; EFSA: höchstens 200 mg auf einmal, 400 mg am Tag");
  assert.equal(lines({ ...CAFFEINE, mg_per_kg: null, unknown_steps: 1 })[0], "Koffein: mindestens 210 mg (1 Schritt unbekannt) · −60 min 100 mg · 165 min 110 mg");
  // Without a plan or a single known step there is no line.
  assert.deepEqual(lines(null), []);
  assert.deepEqual(lines({ ...CAFFEINE, steps: [{ minute: 0, product: "Gel", mg: null }], total_mg: null, mg_per_kg: null }), []);
  assert.equal(card(READ).children[5].children.length, 3, "a read without caffeine adds no line");
  assert.deepEqual(card({ ...READ, caffeine: CAFFEINE }).children[5].children.slice(3).map(textOf).map((text) => text.slice(0, 8)), ["Koffein:", "Richtwer"]);
});

test("an unknown fibre or fat of a day with entries shows a dash, never 0", () => {
  const section = card({ ...READ, loading: [{ ...READ.loading[0], fiber_g: null, fat_g: null }, READ.loading[1]] });
  assert.equal(textOf(section.children[1].children[2]), "Ziel 700–840 g (10–12 g/kg bei 70 kg) · Ballaststoffe – · Fett –");
});

test("a sum of known values names the entries without one", () => {
  const partial = { ...READ.loading[0], entries_without_fiber: 2, entries_without_fat: 0, entries_without_carbs: 1 };
  const section = card({ ...READ, loading: [partial, READ.loading[1]] });
  assert.equal(textOf(section.children[1].children[2]), "Ziel 700–840 g (10–12 g/kg bei 70 kg) · Ballaststoffe 18 g (2 ohne Angabe) · Fett 45 g · 1 ohne KH-Angabe");
});

test("the editor's payload takes H:MM as seconds, a whole minute and keeps the stored milliliters and sodium", () => {
  const { context } = raceContext();
  const stored = { minute: 30, product: "Gel Orange", product_id: "p1", carbs_g: 40, volume_ml: 150, sodium_mg: 200 };
  const read = { ...READ, plan: { ...READ.plan, target_carbs_g_per_h: 70 } };
  const row = (minute, product, carbs, base) => ({ minute, product, carbs, base });
  const rows = [row("−15", "Gel Orange", "25", undefined), row("30", "Gel Orange", "40", stored), row("", "", "", undefined), row("75", "Iso", "12,5", undefined)];
  assert.deepEqual(JSON.parse(JSON.stringify(context.nutritionRacePayload(read, { start: "09:30", duration: "3:30", rows }))), {
    race_date: "2027-04-25", race_name: "Hannover-Marathon", start_time: "09:30", duration_s: 12600, target_carbs_g_per_h: 70,
    items: [
      { minute: -15, product: "Gel Orange", carbs_g: 25 },
      { minute: 30, product: "Gel Orange", product_id: "p1", volume_ml: 150, sodium_mg: 200, carbs_g: 40 },
      { minute: 75, product: "Iso", carbs_g: 12.5 },
    ],
  });
  // A renamed product drops its link but keeps its amounts; an emptied KH field is unknown, not 0; no start or duration is null.
  const renamed = context.nutritionRacePayload(read, { start: "", duration: "", rows: [row("30", "Gel Zitrone", "", stored)] });
  assert.deepEqual(JSON.parse(JSON.stringify(renamed.items)), [{ minute: 30, product: "Gel Zitrone", volume_ml: 150, sodium_mg: 200 }]);
  assert.equal(renamed.start_time, null);
  assert.equal(renamed.duration_s, null);
  assert.equal(context.nutritionRacePayload({ ...READ, plan: null }, { start: "", duration: "", rows: [] }).target_carbs_g_per_h, null);
});

test("the editor refuses a fractional minute, a missing product and a duration that is not H:MM", () => {
  const { context } = raceContext();
  const send = (duration, ...rows) => () => context.nutritionRacePayload(READ, { start: "", duration, rows: rows.map(([minute, product, carbs]) => ({ minute, product, carbs })) });
  assert.throws(send("3:30", ["30.5", "Gel", "40"]), /ganze Zahl/);
  assert.throws(send("3:30", ["30", "", "40"]), /Produkt/);
  assert.throws(send("3:30", ["30", "Gel", "viel"]), /KH g/);
  for (const duration of ["3", "3:75", "0:00", "abc"]) assert.throws(send(duration), /H:MM/, duration);
  assert.equal(context.nutritionRaceDuration("0:45"), 2700);
  assert.equal(context.nutritionRaceHourMinute(12600), "3:30");
});
