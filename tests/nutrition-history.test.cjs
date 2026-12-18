const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, FakeElement, fakeDocument, textOf } = require("./frontend-harness.cjs");


const WEEK = ["nutritionWeekStart", "nutritionChartDays", "nutritionChartRows", "nutritionRunLabel", "nutritionEmptyRunRow", "nutritionWeekValue"];
const context = extractFunctions("nutrition.js", WEEK);

test("the diary's Heute button is disabled while today is shown and enabled on another day (#4604)", () => {
  const nodes = {
    "#nutritionDate": { value: "" }, "#nutritionDateName": { textContent: "" }, "#nutritionToday": { disabled: false },
  };
  const ctx = extractFunctions("nutrition.js", ["syncNutritionDateName", "nutritionDayName"], { document: { querySelector: (selector) => nodes[selector] }, todayIso: () => "2026-11-16" });
  ctx.syncNutritionDateName();
  assert.equal(nodes["#nutritionToday"].disabled, true, "an empty field is today");
  assert.match(nodes["#nutritionDateName"].textContent, /^Heute · /);
  nodes["#nutritionDate"].value = "2026-11-15";
  ctx.syncNutritionDateName();
  assert.equal(nodes["#nutritionToday"].disabled, false);
  nodes["#nutritionDate"].value = "2026-11-16";
  ctx.syncNutritionDateName();
  assert.equal(nodes["#nutritionToday"].disabled, true);
});

// Gitar #3269: the energy table lives in the diary since #3252.
test("logout clears the diary's energy table and a diary refresh reads it again", () => {
  const cleared = [];
  const nodes = new Map();
  const node = (selector) => nodes.get(selector) || nodes.set(selector, { value: "", hidden: false, close() {}, replaceChildren() { cleared.push(selector); } }).get(selector);
  const document = { getElementById: (id) => node(id), querySelector: (selector) => node(selector) };
  let resets = 0;
  const loads = [];
  const ctx = extractFunctions("nutrition.js", ["resetNutritionView", "clearNutritionOnlineSearch", "nutritionOnlineQuery", "nutritionRefresh", "syncNutritionDateName", "nutritionDayName", "setNutritionAddButtons", "nutritionDraftsOn"], {
    document, addDateKey: () => "2026-11-19", resetSkinfolds() {}, stopNutritionBarcode() {}, resetEnergy: () => { resets += 1; },
    loadNutrition: (options) => loads.push(options),
    nutritionLoadSequence: 0, nutritionProductLoadSequence: 0, nutritionLookupResultShown: false,
    nutritionProductSectionsOpen: {}, nutritionProductSearchShown: "", nutritionProductSectionsBeforeSearch: null, nutritionProductForUse: null,
    AppViewRefresh: { create: (config) => config }, api() {}, waitForSyncJob() {}, state: {}, todayIso: () => "2026-11-16",
  });
  ctx.resetNutritionView();
  assert.ok(cleared.includes("nutritionEnergy"), "the previous athlete's table does not stay in the diary");
  ctx.nutritionRefresh.reload("nutrition/diary");
  assert.equal(resets, 1, "the diary refresh forgets the energy read");
  assert.equal(loads.length, 1);
});

// #3100 part 2: a meal flagged as estimated says so and its button flips the flag with undo.
test("a diary card marks an estimated meal and its button flips the flag", async () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const calls = [];
  let resets = 0;
  const receipts = [];
  const opened = [];
  const status = { textContent: "" };
  const ctx = extractFunctions("nutrition.js", ["nutritionMealTitle", "NUTRITION_MEAL_LABELS", "NUTRITION_STORED_MEAL_LABELS", "NUTRITION_SOURCE_LABELS", "nutritionCard", "nutritionSessionBlock", "nutritionEstimateChip", "nutritionDeleteButton", "nutritionEditButton", "markNutritionEstimate"], {
    h, document: { querySelector: () => status },
    messageActionButton: (icon, label) => h("button", { "aria-label": label }, icon), openNutritionMealEdit: (item) => opened.push(item.id),
    createStatusChip: (label) => h("span", null, label),
    nutritionBasisLabel: () => "", nutritionComponentDetails: () => null,
    nutritionNumber: (value) => String(value), AppFormat: { number: String },
    deleteNutritionEntry() {}, requestConfirmation: async () => true,
    api: async (path, options) => { calls.push([path, JSON.parse(options.body)]); return { change: { id: "c1" } }; },
    resetEnergy: () => { resets += 1; }, loadNutrition: async () => {},
    showNutritionReceipt: (_status, message, change) => receipts.push([message, change.id]),
  });
  const meal = { id: "m1", meal_type: "dinner", logged_at: "2026-11-16T19:30:00", description: "Pizza", kcal: 950, source: "manual", sync_state: "local" };
  const flagged = ctx.nutritionCard({ ...meal, estimate_uncertain: true }, false);
  assert.match(textOf(flagged.children[0]), /Menge geschätzt/);
  // The card keeps only the pencil and the trash icon in its head; the estimate mark and "Als Mahlzeit speichern"
  // moved into the edit dialog (#4305).
  const buttons = (card) => card.children.filter((child) => child.tagName === "BUTTON").map(textOf);
  const icons = (card) => card.children[0].children.filter((child) => child.tagName === "BUTTON").map((child) => child.attributes["aria-label"]);
  assert.deepEqual(buttons(flagged), []);
  assert.deepEqual(icons(flagged), ["Mahlzeit bearbeiten: Pizza", "Mahlzeit löschen: Pizza"]);
  const plain = ctx.nutritionCard(meal, false);
  assert.doesNotMatch(textOf(plain.children[0]), /geschätzt/);
  assert.deepEqual(buttons(plain), []);
  assert.deepEqual(icons(plain), ["Mahlzeit bearbeiten: Pizza", "Mahlzeit löschen: Pizza"]);
  // The pencil in the head opens the meal's components; a template has none.
  const pencil = plain.children[0].children[1];
  assert.equal(pencil.attributes["aria-label"], "Mahlzeit bearbeiten: Pizza");
  pencil.fire("click");
  assert.deepEqual(opened, ["m1"]);
  assert.equal(ctx.nutritionCard({ ...meal, name: "Vorlage" }, true).children[0].tagName, "H3");
  await ctx.markNutritionEstimate(meal);
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [["/api/nutrition/entry/estimate", { id: "m1", estimate_uncertain: true }]]);
  assert.equal(resets, 1, "the energy table reads again");
  assert.deepEqual(JSON.parse(JSON.stringify(receipts)), [["Als geschätzt markiert.", "c1"]]);
});

// #4866: meals stored as before or during a session keep their label and type; no new entry gets them.
test("a stored session meal keeps its label and stays selectable only in its own edit", async () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const labels = extractFunctions("nutrition.js", ["NUTRITION_MEAL_LABELS", "NUTRITION_STORED_MEAL_LABELS", "nutritionMealTitle"]);
  assert.equal(labels.nutritionMealTitle({ meal_type: "pre_session", logged_at: "2026-11-16T07:00:00" }), "07:00 · Vor der Einheit");
  assert.equal(labels.nutritionMealTitle({ meal_type: "during_session", logged_time_known: false }), "Während der Einheit");
  assert.equal(labels.NUTRITION_MEAL_LABELS.pre_session, undefined, "never offered for a new entry");
  const options = async (mealType) => {
    const type = h("select");
    const node = () => ({ textContent: "" });
    const edit = extractFunctions("nutrition-meal-edit.js", ["openNutritionMealEdit"], {
      h, api: async () => ({ components: [], revision: "r1" }), state: { sessionGeneration: 1 },
      document: { querySelector: () => node() }, nutritionMealTitle: () => "", setSaving() {},
      nutritionMealEditNodes: () => ({ type, subtitle: node(), status: node(), estimate: node(), save: node(), root: node() }),
      renderNutritionMealEdit() {}, showAccessibleDialog() {}, nutritionComponentOrigin: () => "",
      NUTRITION_MEAL_LABELS: labels.NUTRITION_MEAL_LABELS, NUTRITION_STORED_MEAL_LABELS: labels.NUTRITION_STORED_MEAL_LABELS,
    });
    await edit.openNutritionMealEdit({ id: "m1", meal_type: mealType, meal_date: "2026-11-16", logged_at: "2026-11-16T07:00:00" });
    return type.children.map(textOf);
  };
  assert.deepEqual(await options("pre_session"), ["Frühstück", "Mittagessen", "Abendessen", "Snack", "Vor der Einheit"]);
  assert.deepEqual(await options("dinner"), ["Frühstück", "Mittagessen", "Abendessen", "Snack"]);
});

test("weekly chart averages observed days independently and preserves empty weeks", () => {
  const days = Array.from({ length: 91 }, (_, index) => ({ date: new Date(Date.UTC(2026, 0, index + 1)).toISOString().slice(0, 10), intake_kcal: null, expenditure_kcal: null, balance_kcal: null }));
  days[0].intake_kcal = 0;
  days[1].intake_kcal = 2000;
  days[1].expenditure_kcal = 2400;
  days[1].balance_kcal = -400;
  days[90].expenditure_kcal = 2100;
  const weeks = context.nutritionChartDays(days);
  // Calendar weeks (#3930): 91 days from a Thursday are 14 weeks, the first and the last partial; 4 weeks keep their days (#3704).
  assert.equal(weeks.length, 14);
  assert.deepEqual([weeks[0].week_start, weeks[1].week_start, weeks[0].end_date], ["2025-12-29", "2026-01-05", "2026-01-04"]);
  assert.equal(context.nutritionChartDays(Array.from({ length: 182 }, (_, index) => ({ date: new Date(Date.UTC(2026, 0, 5 + index)).toISOString().slice(0, 10) }))).length, 26);
  assert.equal(weeks[0].balance_kcal_days, 1);
  assert.equal(weeks[0].balance_kcal, -400);
  assert.equal(weeks[1].balance_kcal, null);
  assert.equal(weeks[0].intake_kcal, 1000);
  assert.equal(weeks[0].intake_kcal_days, 2);
  assert.equal(weeks[0].expenditure_kcal_days, 1);
  assert.equal(weeks[1].intake_kcal_days, 0);
  assert.equal(weeks[0].expenditure_kcal, 2400);
  assert.equal(weeks[1].intake_kcal, null);
  assert.equal(weeks[1].expenditure_kcal, null);
  assert.equal(weeks[13].expenditure_kcal, 2100);
  assert.equal(weeks[0].date, days[0].date);
  assert.equal(weeks[13].end_date, days[90].date);
  assert.equal(context.nutritionChartDays(days.slice(0, 28)).length, 28);
});

const BALANCE = ["NUTRITION_WEEK_MACROS", "nutritionStatTile", "nutritionMacroCard", "nutritionGoalText", "nutritionBalanceCard", "nutritionPeriodText", "nutritionDayLabel", "nutritionWeekShown", "nutritionWeekValue", "nutritionChartSeries", "nutritionChartBalance", "nutritionRowLabel", "nutritionChartDayRow", "nutritionDayChip"];

// #3704: the Bilanz card's hero is the mean balance per day, coloured by its distance to the goal.
test("the Bilanz and Makros cards: hero by goal distance, three tiles, no empty Zucker, Ballaststoffe or Salz tile", () => {
  const markValueMissing = (node, text = "nicht erfasst") => { node.textContent = text; node.missing = true; return node; };
  const setValueWithUnit = (node, text) => { node.textContent = text; };
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const verlauf = extractFunctions(["body-charts.js", "energy.js"], ["ANALYSIS_PERIODS", "analysisPeriod", "verlaufPeriod", "verlaufHead", "verlaufGoalDistance"], { h, nutritionHistoryPeriod: "28d" });
  const ctx = extractFunctions("nutrition.js", BALANCE, {
    h, markValueMissing, setValueWithUnit, nutritionExpenditureDate: (date) => date.split("-").reverse().join("."),
    AppFormat: { number: (value) => Math.round(value).toLocaleString("de-DE") }, formatWhole: (value) => String(value),
    verlaufPeriod: verlauf.verlaufPeriod, verlaufHead: verlauf.verlaufHead, verlaufGoalDistance: verlauf.verlaufGoalDistance,
  });
  const averages = (days) => ({ intake_kcal: { value: 2200, days }, expenditure_kcal: { value: 2500, days }, carbs_g: { value: 250, days }, protein_g: { value: 120, days }, fat_g: { value: 70, days }, sugar_g: { value: null, days: 0 }, fiber_g: { value: 28.4, days: 2 }, salt_g: { value: 5.5, days: 3 } });
  const week = (balance, paired) => ({ days: Array(28).fill({ date: "2026-01-01" }), start_date: "2026-10-22", end_date: "2026-11-18", balance_kcal: balance, balance_days: paired, averages: averages(paired), expenditure_source: "own" });
  const lose = { goal: "lose", goal_kcal: 300 };
  // −8,400 over 28 days is −300 a day: the goal itself, "near".
  const card = ctx.nutritionBalanceCard(week(-8400, 28), lose);
  assert.equal(textOf(card.children[0]), "Bilanz22.10.–18.11.2026 · Bilanz an 28 von 28 Tagen");
  const hero = card.children[1];
  assert.equal(hero.dataset.goalDistance, "near");
  assert.equal(textOf(hero), "-300 kcalØ pro TagZiel −300");
  assert.deepEqual(card.children[2].children.map(textOf), ["Aufnahme2.200 kcalØ pro Tag · an 28 Tagen", "Verbrauch2.500 kcalØ pro Tag · aus deinen Daten", "Summe-8.400 kcal"]);
  // 200 off the goal is "mid", more than 350 "far"; a surplus against a loss goal is far.
  assert.equal(ctx.nutritionBalanceCard(week(-2800, 28), lose).children[1].dataset.goalDistance, "mid");
  assert.equal(ctx.nutritionBalanceCard(week(11200, 28), lose).children[1].dataset.goalDistance, "far");
  assert.equal(textOf(ctx.nutritionBalanceCard(week(11200, 28), { goal: "build", goal_kcal: 400 }).children[1]), "+400 kcalØ pro TagZiel +400");
  // Without a goal the hero keeps its own colour and names none; a partial period names its days.
  const free = ctx.nutritionBalanceCard(week(-600, 3), null);
  assert.deepEqual(free.children[1].dataset, {});
  assert.equal(textOf(free.children[1]), "-200 kcalØ pro Tag");
  assert.match(textOf(free.children[0]), /Bilanz an 3 von 28 Tagen$/);
  assert.equal(ctx.nutritionBalanceCard(week(null, 0), lose).children[1].children[0].missing, true);
  // Zucker, Ballaststoffe and Salz show only when logged on any day of the period: no empty tile.
  const macros = ctx.nutritionMacroCard(week(-8400, 28));
  assert.equal(textOf(macros.children[0]), "Makros4 Wochen · Ø pro Tag");
  assert.deepEqual(macros.children[1].children.map((tile) => textOf(tile.children[0])), ["Kohlenhydrate", "Protein", "Fett", "Ballaststoffe", "Salz"]);
  assert.equal(macros.children[1].children.some((tile) => tile.children[1].missing), false);
  // A cached period without a fibre average (an older payload) shows no tile and does not throw.
  const { fiber_g: _fiber, ...older } = week(-8400, 28).averages;
  const olderTiles = ctx.nutritionMacroCard({ ...week(-8400, 28), averages: older }).children[1].children;
  assert.deepEqual(olderTiles.map((tile) => textOf(tile.children[0])), ["Kohlenhydrate", "Protein", "Fett", "Salz"]);
  // A Tagesverlauf row: its two bars and the balance on the right, coloured by the goal distance.
  const day = { date: "2026-10-22", intake_kcal: 2000, expenditure_kcal: 2300, balance_kcal: -300 };
  const row = ctx.nutritionChartDayRow(day, 2300, lose);
  assert.deepEqual(row.children[1].children.map((bars) => bars.className), ["nutrition-week-chart-series is-intake", "nutrition-week-chart-series is-expenditure"]);
  assert.equal(row.children[2].dataset.goalDistance, "near");
  assert.equal(textOf(row.children[2]), "-300");
  assert.deepEqual(ctx.nutritionChartDayRow({ ...day, balance_kcal: null }, 2300, lose).children[2].dataset, {});
  // #4580: a period is compared with its own aim (`aim_kcal`, the 28 days' effective mean), and a day of
  // today's week with its own deficit: a protected day (0) that met its target is "near", not "mid".
  const scheduled = { ...lose, aim_kcal: 100, day_aims: { "2026-10-22": 0 } };
  const aimed = ctx.nutritionBalanceCard(week(-8400, 28), scheduled).children[1];
  assert.equal(aimed.dataset.goalDistance, "mid");
  assert.equal(textOf(aimed), "-300 kcalØ pro TagZiel −100");
  const rest = { ...day, balance_kcal: 0 };
  assert.equal(ctx.nutritionChartDayRow(rest, 2300, scheduled).children[2].dataset.goalDistance, "near");
  assert.equal(ctx.nutritionChartDayRow(rest, 2300, lose).children[2].dataset.goalDistance, "mid");
  // A day outside the schedule keeps the set goal; a week row (no date) takes the period's aim.
  assert.equal(ctx.nutritionChartDayRow({ ...rest, date: "2026-10-01" }, 2300, scheduled).children[2].dataset.goalDistance, "mid");
  assert.equal(ctx.nutritionChartBalance(-300, scheduled).dataset.goalDistance, "mid");
  assert.equal(ctx.nutritionChartBalance(-300, lose).dataset.goalDistance, "near");
});

// #3852: the energy read follows every change of the day's entries the read consumes, not only kcal.
test("the diary's intake key changes with kcal, macros or the estimate flag of an entry", () => {
  const { nutritionIntakeKey } = extractFunctions("nutrition.js", ["nutritionIntakeKey"]);
  const meal = { id: "a", kcal: 640, protein_g: 20, carbs_g: 90, fat_g: 15, estimate_uncertain: false };
  const day = (entry) => ({ date: "2026-11-21", total_kcal: entry.kcal, entries: [entry] });
  const shown = nutritionIntakeKey(day(meal));
  assert.equal(nutritionIntakeKey(day({ ...meal })), shown);
  for (const change of [{ kcal: 700 }, { protein_g: 40 }, { estimate_uncertain: true }]) {
    assert.notEqual(nutritionIntakeKey(day({ ...meal, ...change })), shown, JSON.stringify(change));
  }
});

// #3930 N-01: the start of a period across a year keeps its year, and the days of a long period name theirs.
test("a Verlauf period keeps the year of its start, and a long period labels its days with the year", () => {
  const vm = require("node:vm");
  const ctx = extractFunctions("nutrition.js", ["nutritionExpenditureDate", "nutritionDayLabel", "nutritionPeriodText", "nutritionWeekShown"]);
  assert.equal(ctx.nutritionPeriodText("2025-11-22", "2026-11-21"), "22.11.2025–21.11.2026");
  assert.equal(ctx.nutritionPeriodText("2026-10-22", "2026-11-18"), "22.10.–18.11.2026");
  assert.equal(ctx.nutritionDayLabel("2026-11-18"), "18.11", "no year without a week on screen");
  vm.runInContext("nutritionWeekShown = { days: new Array(28) }", ctx);
  assert.equal(ctx.nutritionDayLabel("2026-11-18"), "18.11");
  vm.runInContext("nutritionWeekShown = { days: new Array(365) }", ctx);
  assert.equal(ctx.nutritionDayLabel("2026-11-18"), "18.11.2026");
});

// #3930 N-06: only a missing confidence hides the line; a photo read of 0 is the lowest reading and keeps its warning.
test("the confidence line is hidden for a manual product and shown, with its warning, for a photo read of 0", () => {
  const line = { hidden: false, textContent: "" };
  const checklist = { hidden: false, replaceChildren() {} };
  const form = { querySelector: (selector) => (selector === "[data-extraction-confidence]" ? line : checklist), elements: { namedItem: () => null } };
  const { setNutritionProductConfidence } = extractFunctions("nutrition.js", ["setNutritionProductConfidence"], { h: () => ({}) });
  setNutritionProductConfidence(form, { confidence: null });
  assert.deepEqual([line.hidden, line.textContent], [true, ""]);
  setNutritionProductConfidence(form, { confidence: 0 });
  assert.equal(line.hidden, false);
  assert.match(line.textContent, /^Erkennungssicherheit: 0 %\. Geringe Erkennungssicherheit/);
  setNutritionProductConfidence(form, { confidence: 0.9 });
  assert.match(line.textContent, /^Erkennungssicherheit: 90 %\. Erkannte Werte/);
});

// #5099: a value saved from a web page names its page under the field, a safe http(s) link, gone once the value changes.
test("a field filled from a web page names it under the field until its value changes", () => {
  const inputs = {};
  const input = (name, value) => {
    const listeners = [];
    inputs[name] = { value, links: [], addEventListener: (_type, listener) => listeners.push(listener), after(link) { this.links.push(link); }, type(text) { this.value = text; listeners.forEach((listener) => listener()); } };
    return inputs[name];
  };
  for (const [name, value] of [["saturated_fat_g", "1.2"], ["fiber_g", "3"], ["salt_g", "0.4"], ["sugar_g", "2"]]) input(name, value);
  const form = { elements: { namedItem: (name) => inputs[name] || null } };
  const h = (tag, props, text) => ({ tag, ...props, text, hidden: false });
  const { setNutritionProductSources } = extractFunctions("nutrition.js", ["setNutritionProductSources"], { h, URL });
  const marks = { saturated_fat_g: { origin: "manual", source_url: "https://shop.example/oat-bread" } };
  // A lookup hit or an unsaved product keeps no marks when saved: no line.
  setNutritionProductSources(form, { filled_fields: marks });
  setNutritionProductSources(form, { id: "off:4000000000000", data_origin: "local_database", filled_fields: marks });
  assert.deepEqual(inputs.saturated_fat_g.links, []);
  setNutritionProductSources(form, { id: "own-1", filled_fields: {
    saturated_fat_g: { origin: "manual", source_url: "https://shop.example/oat-bread" },
    fiber_g: { origin: "manual", source_url: "javascript:alert(1)" },
    salt_g: { origin: "open_food_facts", fetched_at: "2026-12-18" },
    sugar_g: { origin: "bls", source_url: "https://bls.example" },
  } });
  const [link] = inputs.saturated_fat_g.links;
  assert.deepEqual([link.tag, link.href, link.rel, link.target, link.text], ["a", "https://shop.example/oat-bread", "noopener noreferrer", "_blank", "Web: shop.example ↗"]);
  // No link for another scheme, a database origin or a field without a page.
  assert.deepEqual([inputs.fiber_g.links, inputs.salt_g.links, inputs.sugar_g.links], [[], [], []]);
  inputs.saturated_fat_g.type("1.5");
  assert.equal(link.hidden, true);
  inputs.saturated_fat_g.type("1.2");
  assert.equal(link.hidden, false);
});

// #3930 N-02: a week row names its Monday, the week that holds today says so, and an empty run is one label.
test("a Verlauf week row reads Woche ab with its Monday, the current one Diese Woche, a run of empty days one range", () => {
  const ctx = extractFunctions("nutrition.js", ["nutritionExpenditureDate", "nutritionDayLabel", "nutritionWeekShown", "nutritionWeekStart", "nutritionRowLabel", "nutritionRunLabel"], { todayIso: () => "2026-03-31" });
  assert.equal(ctx.nutritionRowLabel({ date: "2026-01-01", end_date: "2026-01-04", week_start: "2025-12-29" }), "Woche ab 29.12.");
  // The Verlauf ends yesterday: the week of today holds days up to the 30th only.
  assert.equal(ctx.nutritionRowLabel({ date: "2026-03-30", end_date: "2026-03-30", week_start: "2026-03-30" }), "Diese Woche");
  assert.equal(ctx.nutritionRowLabel({ date: "2026-03-30" }), "30.03");
  assert.equal(ctx.nutritionRunLabel({ start: "2026-02-01", end: "2026-02-09" }), "01.02–09.02");
  assert.equal(ctx.nutritionRunLabel({ start: "2026-02-01", end: "2026-02-01" }), "01.02");
});

// #4037 N-10: the diary's date names its weekday, today says so; a BLS meal names its source short.
test("the diary date names its weekday and a BLS source its short name", () => {
  const ctx = extractFunctions("nutrition.js", ["nutritionDayName", "nutritionFoodSource"]);
  assert.equal(ctx.nutritionDayName("2026-11-23", "2026-11-23"), "Heute · Montag");
  assert.equal(ctx.nutritionDayName("2026-11-22", "2026-11-23"), "Sonntag");
  assert.equal(ctx.nutritionFoodSource("Max Rubner-Institut (2025): Bundeslebensmittelschlüssel (BLS), Version 4.0"), "BLS");
  assert.equal(ctx.nutritionFoodSource("Open Food Facts"), "Open Food Facts");
});

// #4912: "Verpflegung lange Einheiten" rows, newest first, unknown values as "–", the band dashed.
test("the Verlauf's fuelling card shows each long session's carbohydrates per hour against the advised band", () => {
  const document = fakeDocument();
  const { verlaufHead } = extractFunctions("energy.js", ["verlaufHead"], { document });
  const ctx = extractFunctions(["nutrition.js", "nutrition-tolerance.js"], ["NUTRITION_SPORTS", "nutritionHourMinute", "NUTRITION_FUELLING_SCALE_G", "nutritionFuellingTrack", "nutritionFuellingTitle", "nutritionFuellingRow", "renderNutritionFuelling",
    "NUTRITION_TOLERANCE_MARKS", "NUTRITION_TOLERANCE_SYMPTOMS", "nutritionToleranceText", "nutritionToleranceLine", "nutritionProductsCard"], { document, verlaufHead });
  const high = { step: "high", low_g: 60, high_g: 120, established_max_g: 90 };
  const session = (extra) => ({ id: "a", sport: "run", started_at_local: "2026-12-06T09:00:00", duration_s: 9060, advised: high, during: { entries: 2, carbs_g_per_h: 74, ml_per_h: 480, sweat_loss_ml_per_h: 910, sodium_mg_per_h: 310 }, before: { entries: 1, carbs_g_per_kg: 1.57, minutes_before: 160 }, ...extra });
  const card = (sessions) => { ctx.renderNutritionFuelling({ weeks: 8, sessions }); return document.querySelector("#nutritionFuellingCards").children[0]; };
  const [first] = card([session()]).children.slice(1).flat();
  assert.match(textOf(first.children[0]), /^06\.12 · Lauf 2:31 h74 g\/h$/);
  assert.equal(textOf(first.children[2]), "Getrunken 480 ml/h (Garmin-Schweiß 910) · Natrium 310 mg/hVorher 1,6 g/kg, 2:40 h vor Start");
  // 74 of 120 g/h filled; the band 60 to 120 starts half way.
  const [bar, band] = first.children[1].children;
  assert.equal(bar.style.width, `${74 / 120 * 100}%`);
  assert.deepEqual([band.style.left, band.style.width], ["50%", "50%"]);
  assert.equal(textOf(card([session()]).children[0]), "Verpflegung lange Einheiten8 Wochen · KH pro Stunde, Ziel gestrichelt");

  // Unknown is "–", never 0: no sweat estimate leaves its part out, no sodium or weight shows a dash.
  const [unknown] = card([session({ during: { entries: 1, carbs_g_per_h: null, ml_per_h: null, sweat_loss_ml_per_h: null, sodium_mg_per_h: null }, before: { entries: 0, carbs_g_per_kg: null, minutes_before: null } })]).children.slice(1).flat();
  assert.match(textOf(unknown.children[0]), /–$/);
  assert.equal(textOf(unknown.children[2]), "Getrunken – · Natrium –Vorher –");
  assert.deepEqual(unknown.children[1].children.map((node) => node.className), ["nutrition-fuelling-band"], "no bar without a value");

  // Nothing logged during the session says so; a step without a gram band draws no band.
  const [empty] = card([session({ advised: { step: "none", low_g: 0, high_g: 0 }, during: { entries: 0, carbs_g_per_h: null }, before: { entries: 0 } })]).children.slice(1).flat();
  assert.equal(textOf(empty.children[2]), "Nichts während der Einheit eingetragen");
  assert.equal(empty.children[1].children.length, 0);
  const rinse = card([session({ advised: { step: "mouth_rinse", low_g: null, high_g: null } })]).children.slice(1).flat()[0];
  assert.equal(rinse.children[1].children.length, 1, "only the bar");

  // Above the established 90 g/h the value says so, and the bar stops at the track's end.
  const [flagged] = card([session({ during: { entries: 1, carbs_g_per_h: 100, ml_per_h: 1, sweat_loss_ml_per_h: null, sodium_mg_per_h: 1 } })]).children.slice(1).flat();
  assert.match(textOf(flagged.children[0]), /100 g\/h · noch nicht gesichert$/);
  const [over] = card([session({ during: { entries: 1, carbs_g_per_h: 130 } })]).children.slice(1).flat();
  assert.equal(over.children[1].children[0].style.width, "100%");
  const [ninety] = card([session({ during: { entries: 1, carbs_g_per_h: 90 } })]).children.slice(1).flat();
  assert.doesNotMatch(textOf(ninety.children[0]), /gesichert/);
  assert.equal(textOf(card([])), "Keine langen Einheiten in den letzten 8 Wochen.", "no card without a session, the tab says so");
});

// #4925: each fuelling row names the gut tolerance and opens a small dialog; a second card lists it per product.
const TOLERANCE = ["NUTRITION_SPORTS", "nutritionHourMinute", "nutritionFuellingTitle", "NUTRITION_TOLERANCE_PATH", "NUTRITION_TOLERANCE_MARKS", "NUTRITION_TOLERANCE_SYMPTOMS", "nutritionToleranceSession",
  "nutritionToleranceText", "nutritionToleranceLine", "nutritionToleranceChips", "nutritionTolerancePayload", "openNutritionToleranceDialog", "saveNutritionTolerance", "nutritionProductsCard"];

test("a fuelling row names the gut tolerance: Eintragen at first, then the pencil (#4925, #4279)", () => {
  const ctx = extractFunctions(["components.js", "nutrition.js", "nutrition-tolerance.js"], ["messageActionButton", ...TOLERANCE], { document: fakeDocument() });
  assert.equal(ctx.nutritionToleranceText(null), "Magen: noch nicht eingetragen");
  assert.equal(ctx.nutritionToleranceText({ mark: "mild", symptoms: ["nausea", "bloating"] }), "Magen: leichte Probleme · Übelkeit, Völlegefühl/Blähungen");
  assert.equal(ctx.nutritionToleranceText({ mark: "good", symptoms: [] }), "Magen: gut vertragen");
  assert.equal(ctx.nutritionToleranceText({ mark: "stopped", symptoms: ["diarrhoea", "reflux", "stitch"] }), "Magen: Verpflegung abgebrochen · Durchfall/Toilettenpause, Aufstoßen/Sodbrennen, Seitenstechen");
  const line = (tolerance) => { const node = ctx.nutritionToleranceLine({ id: "g1", tolerance }); return [textOf(node.children[0]), textOf(node.children[1]), node.children[1].className]; };
  assert.deepEqual(line(null), ["Magen: noch nicht eingetragen", "Eintragen", "secondary-button"]);
  const edit = ctx.nutritionToleranceLine({ id: "g1", tolerance: { mark: "good", symptoms: [] } });
  assert.equal(textOf(edit.children[0]), "Magen: gut vertragen");
  assert.equal(edit.children[1].className, "message-action");
  assert.equal(edit.children[1].title, "Magen-Eintrag ändern");
});

test("the tolerance dialog offers three levels and five symptoms and sends the choice with the session (#4925)", async () => {
  const document = fakeDocument();
  const calls = [];
  const loads = [];
  const receipts = [];
  let failure = null;
  const ctx = extractFunctions(["nutrition.js", "nutrition-tolerance.js"], TOLERANCE, {
    document,
    api: async (path, options) => { calls.push([path, JSON.parse(options.body)]); if (failure) throw failure; return { change: { id: "c1" } }; },
    loadNutritionFuelling: async (isCurrent, fresh) => { loads.push([isCurrent(), fresh]); },
    showNutritionReceipt: (_status, message, change) => receipts.push([message, change.id]),
  });
  let opened = 0;
  document.querySelector("#nutritionToleranceDialog").showModal = () => { opened += 1; };
  document.querySelector("#nutritionToleranceDialog").close = () => { opened -= 1; };
  const session = { id: "g1", sport: "run", started_at_local: "2026-12-06T09:00:00", duration_s: 9060, tolerance: { mark: "mild", symptoms: ["stitch"] } };
  const open = (found) => {
    ctx.openNutritionToleranceDialog(found);
    const inputs = [...document.querySelector("#nutritionToleranceMark .chip-group").children, ...document.querySelector("#nutritionToleranceSymptoms .chip-group").children].map((label) => label.children[0]);
    document.querySelectorAll = () => inputs;
    return inputs;
  };
  const inputs = open(session);
  assert.equal(opened, 1);
  assert.equal(textOf(document.querySelector("#nutritionToleranceTitle")), "Magen · 06.12 · Lauf 2:31 h");
  assert.deepEqual(inputs.map((input) => [input.type, input.name, input.value, input.checked]), [
    ["radio", "mark", "good", false], ["radio", "mark", "mild", true], ["radio", "mark", "stopped", false],
    ["checkbox", "symptoms", "nausea", false], ["checkbox", "symptoms", "stitch", true], ["checkbox", "symptoms", "bloating", false], ["checkbox", "symptoms", "diarrhoea", false], ["checkbox", "symptoms", "reflux", false],
  ]);
  assert.deepEqual(inputs.slice(0, 3).map((input) => input.required), [true, true, true], "a level is required");
  assert.deepEqual([...document.querySelector("#nutritionToleranceMark .chip-group").children, ...document.querySelector("#nutritionToleranceSymptoms .chip-group").children].map((label) => textOf(label)),
    ["gut vertragen", "leichte Probleme", "Verpflegung abgebrochen", "Übelkeit", "Seitenstechen", "Völlegefühl/Blähungen", "Durchfall/Toilettenpause", "Aufstoßen/Sodbrennen"]);
  // The athlete picks "abgebrochen" and replaces the symptoms; the save sends the session, the level and the symptoms.
  [inputs[1].checked, inputs[2].checked, inputs[4].checked, inputs[7].checked] = [false, true, false, true];
  await ctx.saveNutritionTolerance();
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [["/api/nutrition/session-tolerance", { garmin_activity_id: "g1", mark: "stopped", symptoms: ["reflux"] }]]);
  assert.deepEqual([opened, loads, receipts], [0, [[true, true]], [["Magen gespeichert.", "c1"]]], "closed, read again, with a receipt");
  // A new entry starts without a choice and without symptoms; a failed save keeps the dialog open and says why.
  assert.deepEqual(open({ ...session, tolerance: null }).map((input) => input.checked), Array(8).fill(false));
  failure = new Error("Ungültige Verträglichkeit.");
  await ctx.saveNutritionTolerance();
  assert.equal(opened, 1);
  assert.equal(loads.length, 1);
  assert.equal(textOf(document.querySelector("#nutritionToleranceStatus")), "Ungültige Verträglichkeit.");
  // Without a level the payload carries none.
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.nutritionTolerancePayload("g2", []))), { symptoms: [], garmin_activity_id: "g2" });
});

test("the Verlauf lists each product's sessions, highest rate and tolerated sessions (#4925)", () => {
  const document = fakeDocument();
  const { verlaufHead } = extractFunctions("energy.js", ["verlaufHead"], { document });
  const ctx = extractFunctions(["nutrition.js", "nutrition-tolerance.js"], TOLERANCE, { document, verlaufHead });
  const card = ctx.nutritionProductsCard({ weeks: 8, products: [
    { name: "Gel Orange", sessions: 4, max_g_per_h: 74.4, good: 3 }, { name: "Banane", sessions: 2, max_g_per_h: null, good: 0 } ] });
  assert.equal(textOf(card.children[0]), "Verträglichkeit pro Produkt8 Wochen");
  const table = card.children[1].children[0];
  assert.deepEqual(table.children[0].children[0].children.map(textOf), ["Produkt", "Einheiten", "bis g/h", "gut vertragen"]);
  assert.deepEqual(table.children[1].children.map((row) => row.children.map(textOf)), [["Gel Orange", "4", "74", "3 von 4"], ["Banane", "2", "–", "0 von 2"]]);
  assert.equal(ctx.nutritionProductsCard({ weeks: 8, products: [] }), null);
  assert.equal(ctx.nutritionProductsCard({ weeks: 8 }), null, "a stored read from before has no table");
});

// #4912: a session-slot entry names its session, the time rule's marked automatic, and offers the day's activities and "Keine".
test("a diary card names the session of a slot entry and links the one the athlete picks", async () => {
  const document = fakeDocument();
  const calls = [];
  const receipts = [];
  const ctx = extractFunctions("nutrition.js", ["NUTRITION_SPORTS", "nutritionHourMinute", "nutritionSessionLabel", "chooseNutritionSession", "nutritionSessionBlock"], {
    document, api: async (path, options) => { calls.push([path, JSON.parse(options.body)]); return { change: { id: "c1" } }; },
    loadNutrition: async () => {}, showNutritionReceipt: (_status, message) => receipts.push(message),
  });
  const run = { id: "g1", sport: "run", started_at_local: "2026-12-06T09:12:00", elapsed_duration_s: 9060 };
  const ride = { id: "g2", sport: "ride", started_at_local: "2026-12-06T16:00:00", elapsed_duration_s: 3600 };
  const block = (extra) => ctx.nutritionSessionBlock({ id: "m1", meal_type: "during_session", ...extra }, [run, ride]);
  const [info, actions] = block({ session: { ...run, automatic: true } });
  assert.equal(textOf(info), "Einheit: Lauf · 09:12 · 2:31 h (automatisch)");
  assert.equal(info.className, "tab-sync-detail");
  assert.deepEqual(actions.children.map(textOf), ["Einheit ändern"]);
  assert.equal(textOf(block({ session: run })[0]), "Einheit: Lauf · 09:12 · 2:31 h");
  // "Einheit ändern" offers the day's activities and "Keine"; a pick sends the activity.
  actions.children[0].fire("click");
  assert.deepEqual(actions.children.map(textOf), ["Lauf · 09:12 · 2:31 h", "Rad · 16:00 · 1:00 h", "Keine"]);
  await actions.children[1].fire("click");
  await actions.children[2].fire("click");
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [["/api/nutrition/entry/session", { id: "m1", session_id: "g2" }], ["/api/nutrition/entry/session", { id: "m1", session_id: null }]]);
  assert.deepEqual(receipts, ["Einheit zugeordnet.", "Einheit entfernt."]);
  // Without a session the choices show at once; "Keine" stays out once chosen.
  const [none, choices] = block({ session: null });
  assert.equal(textOf(none), "Einheit: keine");
  assert.deepEqual(choices.children.map(textOf), ["Lauf · 09:12 · 2:31 h", "Rad · 16:00 · 1:00 h", "Keine"]);
  assert.deepEqual(block({ session: null, session_chosen: true })[1].children.map(textOf), ["Lauf · 09:12 · 2:31 h", "Rad · 16:00 · 1:00 h"]);
  // No activity that day: nothing to choose. An entry without the field (a template, an old read) has no line.
  assert.equal(ctx.nutritionSessionBlock({ session: null }, [])[1], null);
  assert.equal(block({}).length, 0);
});

// #4922: the diary card marks the day by hand; the Verlauf row says so.
test("the diary card offers Automatisch, Vollständig and Nicht werten and saves a choice at once", async () => {
  const document = fakeDocument();
  const status = document.querySelector("#nutritionStatus");
  const calls = [];
  const loads = [];
  const receipts = [];
  let resets = 0;
  let failure = null;
  const { h, diaryFold } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode", "DIARY_FOLD_STORE", "diaryFolds", "diaryFold"], { document });
  const energy = extractFunctions("energy.js", ["ENERGY_DAY_MARKS", "energyDayMarkChoice", "energyDayStatusCard"], {
    h, diaryFold, formatWhole: String, energyDay: () => "2026-12-05", todayIso: () => "2026-12-06", saveDiaryDayMark: (...args) => calls.push(["save", ...args.slice(0, 2)]),
  });
  const ctx = extractFunctions("nutrition.js", ["DIARY_DAY_MARK_RECEIPTS", "saveDiaryDayMark"], {
    document, resetEnergy: () => { resets += 1; }, loadNutrition: async (options) => { loads.push(options); },
    api: async (path, options) => { calls.push([path, options.method, JSON.parse(options.body)]); if (failure) throw failure; return { change: { id: "c1" } }; },
    showNutritionReceipt: (_status, message, change) => receipts.push([message, change.id]),
  });
  const card = (status) => energy.energyDayStatusCard({ day_status: { counted: false, entries: 3, min_entries: 2, min_kcal: 1422, mark: null, ...status } });
  // A day without a mark: three equal choices, Automatisch pressed, the rule's reason.
  const plain = card({ reason: "below_rest_share" });
  const choice = plain.children[2];
  assert.equal(choice.className, "segmented-control energy-day-mark");
  assert.deepEqual(choice.children.map((button) => [textOf(button), button.attributes["aria-pressed"], button.disabled]), [["Automatisch", "true", false], ["Vollständig", "false", false], ["Nicht werten", "false", false]]);
  choice.children[2].fire("click");
  choice.children[1].fire("click");
  choice.children[0].fire("click");
  assert.deepEqual(calls.splice(0), [["save", "2026-12-05", "exclude"], ["save", "2026-12-05", "complete"], ["save", "2026-12-05", null]]);
  // A marked day names the athlete's mark as its reason and presses that choice; "Vollständig" needs an entry.
  const complete = card({ counted: true, reason: "marked_complete", mark: "complete" });
  assert.deepEqual([textOf(complete.children[0]), textOf(complete.children[1])], ["Zählt für dein Modellja", "Von dir als vollständig markiert"]);
  assert.deepEqual(complete.children[2].children.map((button) => button.attributes["aria-pressed"]), ["false", "true", "false"]);
  const excluded = card({ reason: "marked_exclude", mark: "exclude", entries: 0 });
  assert.equal(textOf(excluded.children[1]), "Von dir als nicht gewertet markiert");
  assert.deepEqual(excluded.children[2].children.map((button) => [button.attributes["aria-pressed"], button.disabled]), [["false", false], ["false", true], ["true", false]]);
  // A choice sends the day and the mark, reads the energy and the diary again and offers the undo.
  const button = h("button");
  await ctx.saveDiaryDayMark("2026-12-05", "exclude", button);
  await ctx.saveDiaryDayMark("2026-12-05", null, button);
  assert.deepEqual(calls.splice(0), [["/api/nutrition/day-mark", "PUT", { date: "2026-12-05", mark: "exclude" }], ["/api/nutrition/day-mark", "PUT", { date: "2026-12-05", mark: null }]]);
  assert.deepEqual(JSON.parse(JSON.stringify([resets, loads, receipts])), [2, [{ preserve: true }, { preserve: true }], [["Als nicht gewertet markiert.", "c1"], ["Wertung automatisch.", "c1"]]]);
  failure = new Error("Ein Tag ohne Einträge kann nicht als vollständig markiert werden.");
  await ctx.saveDiaryDayMark("2026-12-05", "complete", button);
  assert.equal(status.textContent, "Wertung konnte nicht gespeichert werden: Ein Tag ohne Einträge kann nicht als vollständig markiert werden.");
  assert.equal(receipts.length, 2);
});

test("a Verlauf day marked by hand carries its own chip, an uncounted day 'zählt nicht' (#4922)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const { nutritionDayChip } = extractFunctions("nutrition.js", ["nutritionDayChip"], { h });
  const chip = (day) => { const found = nutritionDayChip(day); return found ? [found[1].className, textOf(found[1])] : null; };
  assert.deepEqual(chip({ day_status: { counted: true, reason: "marked_complete", mark: "complete" } }), ["status-chip success", "markiert"]);
  assert.deepEqual(chip({ day_status: { counted: false, reason: "marked_exclude", mark: "exclude" } }), ["status-chip warning", "nicht gewertet"]);
  assert.deepEqual(chip({ day_status: { counted: false, reason: "few_entries", mark: null } }), ["status-chip warning", "zählt nicht"]);
  assert.equal(chip({ day_status: { counted: true, reason: "complete", mark: null } }), null);
  assert.equal(chip({ day_status: { counted: false, reason: "no_entries", mark: null } }), null);
  assert.equal(chip({ day_status: null }), null);
  // A week's row has no mark of its own.
  assert.equal(chip({ end_date: "2026-12-06", day_status: { counted: false, reason: "marked_exclude" } }), null);
});

// #4993: "Tag mit Plan" lists the weekly food-group floors below its tiles, from the lazy plan/groups read.
const PLAN_GROUPS = {
  floors: {
    vegetables_fruit: { floor_g: 3850, known_g: 1250, status: "open" },
    nuts_seeds: { floor_g: 175, known_g: 0, status: "open" },
    plant_oil: { floor_g: 70, known_g: 90, status: "reached" },
    legumes: { floor_g: 125, known_g: 125, status: "reached" },
    fish: { floor_g: 120, known_g: 60, status: "open" },
  },
  fat_sources: { g: 130, share_of_fat_pct: 62 },
  unknown: { entries: 2, kcal: 800 },
};
const groupContext = (extra = {}) => extractFunctions("nutrition.js", ["NUTRITION_PLAN_FLOORS", "nutritionGroupList", "nutritionNewChip", "nutritionPlanGroupReads", "renderNutritionPlanGroups"], {
  document: fakeDocument(), AppFormat: require("../public/format.js"), createStatusChip: (label) => Object.assign(new FakeElement("span"), { className: "status-chip", children: [label] }),
  diaryFold: (key, title, hint, ...content) => Object.assign(new FakeElement("details"), { dataset: { fold: key }, children: [title, ...content] }), ...extra,
});

test("the plan's food-group list has a row per floor with its known grams, a bar capped at the floor and the unknown meals (#4993)", () => {
  const [list, fat] = groupContext().nutritionGroupList(PLAN_GROUPS);
  const rows = list.children;
  assert.deepEqual(rows.map((row) => textOf(row.children[0])), ["Obst und Gemüse", "Nüsse und Samen", "Pflanzenöl", "Hülsenfrüchte", "Fisch"]);
  assert.deepEqual(rows.map((row) => textOf(row.children[1])), ["1.250 von 3.850 g", "0 von 175 g", "90 von 70 g", "125 von 125 g", "60 von 120 g"]);
  // 1250 / 3850 = 32.5 %, nothing known is 0 %, more than the floor and exactly the floor both fill the bar, 60 / 120 = 50 %.
  assert.deepEqual(rows.map((row) => Number(row.children[2].children[0].style.width.replace("%", "")).toFixed(1)), ["32.5", "0.0", "100.0", "100.0", "50.0"]);
  assert.equal(rows[0].children[2].attributes["aria-hidden"], "true");
  // The unknown meals are named only where a floor is not reached.
  assert.deepEqual(rows.map((row) => (row.children[3] ? textOf(row.children[3]) : null)), ["2 Einträge unbekannt", "2 Einträge unbekannt", null, null, "2 Einträge unbekannt"]);
  assert.equal(textOf(fat), "Fettquellen 130 g · 62 % des Fetts");
  assert.equal(fat.children.length, 1, "the fat sources are information without a bar");
  const one = groupContext().nutritionGroupList({ ...PLAN_GROUPS, unknown: { entries: 1, kcal: 100 }, fat_sources: { g: 20, share_of_fat_pct: null } });
  assert.equal(textOf(one[0].children[0].children[3]), "1 Eintrag unbekannt");
  assert.equal(textOf(one[1]), "Fettquellen 20 g");
  assert.equal(groupContext().nutritionGroupList({ ...PLAN_GROUPS, unknown: { entries: 0, kcal: 0 } })[0].children[0].children.length, 3);
});

test("the plan's food-group list is left out without floors (#4993)", () => {
  const { nutritionGroupList } = groupContext();
  assert.equal(nutritionGroupList().length, 0);
  assert.equal(nutritionGroupList({ floors: {}, unknown: { entries: 3 } }).length, 0);
});

// #5045: the saturated fat of the labels that state it, its own grey line after the fat sources.
test("the plan's food-group list names the saturated fat share, the unknown entries and no energy share (#5045)", () => {
  const saturated = { g: 142.4, known_fat_g: 486.2, share_of_known_fat_pct: 29, share_of_energy_pct: 12, entries_without: 3 };
  const [, , line] = groupContext().nutritionGroupList({ ...PLAN_GROUPS, saturated });
  assert.equal(line.className, "grp-fat");
  assert.equal(textOf(line), "Gesättigte Fettsäuren 29 % des bekannten Fetts (142 von 486 g) · 3 Einträge ohne Angabe");
  const text = (found) => textOf(groupContext().nutritionGroupList({ ...PLAN_GROUPS, saturated: found })[2]);
  assert.equal(text({ ...saturated, entries_without: 1 }), "Gesättigte Fettsäuren 29 % des bekannten Fetts (142 von 486 g) · 1 Eintrag ohne Angabe");
  assert.equal(text({ ...saturated, entries_without: 0 }), "Gesättigte Fettsäuren 29 % des bekannten Fetts (142 von 486 g)");
  // Without any known fat, or without the read's field, the line is left out.
  assert.equal(groupContext().nutritionGroupList({ ...PLAN_GROUPS, saturated: { ...saturated, known_fat_g: 0, g: 0, share_of_known_fat_pct: null } }).length, 2);
  assert.equal(groupContext().nutritionGroupList(PLAN_GROUPS).length, 2);
});

test("the day line ends with Gesättigte Fettsäuren, unknown as nicht erfasst and a partial sum labelled once (#5045)", () => {
  const document = fakeDocument();
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document });
  const markValueMissing = (node, text = "nicht erfasst") => { node.textContent = text; return node; };
  const ctx = extractFunctions("nutrition.js", ["nutritionMinorLine", "nutritionTotalValue"], {
    document, h, markValueMissing, setValueWithUnit: (node, text) => { node.textContent = text; }, nutritionNumber: String,
  });
  const complete = { total_sugar_g: 12, total_fiber_g: 3, total_salt_g: 1, total_saturated_fat_g: 8 };
  assert.equal(textOf(ctx.nutritionMinorLine(complete, true)), "Zucker 12 g · Ballaststoffe 3 g · Salz 1 g · Gesättigte Fettsäuren 8 g");
  const partial = ctx.nutritionMinorLine({ ...complete, total_saturated_fat_g: null, known_intake_totals: { saturated_fat_g: 5 } }, true);
  assert.equal(textOf(partial), "Zucker 12 g · Ballaststoffe 3 g · Salz 1 g · Gesättigte Fettsäuren 5 gnur erfasste Einträge");
  const unknown = ctx.nutritionMinorLine({ ...complete, total_saturated_fat_g: null }, true);
  assert.equal(textOf(unknown), "Zucker 12 g · Ballaststoffe 3 g · Salz 1 g · Gesättigte Fettsäuren nicht erfasst");
});

test("the neu chip names the new foods in its accessible label (#4993)", () => {
  const chip = groupContext().nutritionNewChip(["Quark", "Linsen"]);
  assert.equal(textOf(chip), "neu");
  assert.equal(chip.attributes["aria-label"], "neu: Quark, Linsen");
  assert.equal(chip.attributes.role, "img");
});

test("the day's plan groups come from one lazy read after the day is drawn and a failure leaves them out (#4993)", async () => {
  const day = { date: "2026-12-13", drafts: [{ id: "d1" }], plan: {} };
  const plan = new FakeElement("section");
  const cards = [{ dataset: { entryId: "d1" }, querySelector: () => title }, { dataset: { entryId: "d2" }, querySelector: () => { throw new Error("no new foods"); } }];
  const title = new FakeElement("h3");
  const reads = [];
  const run = async (answer, shown = day) => {
    const ctx = groupContext({
      state: { sessionGeneration: 1 }, nutritionShownDay: shown,
      document: { ...fakeDocument(), querySelector: () => plan, querySelectorAll: () => cards },
      api: async (path) => { reads.push(path); return answer(); },
    });
    await ctx.renderNutritionPlanGroups(day);
  };
  await run(async () => { throw new Error("offline"); });
  assert.equal(plan.children.length, 0);
  assert.equal(title.children.length, 0);
  await run(async () => ({ ...PLAN_GROUPS, new_foods: { d1: ["Quark"] } }));
  assert.deepEqual(reads, ["/api/nutrition/plan/groups?date=2026-12-13", "/api/nutrition/plan/groups?date=2026-12-13"]);
  // The groups stand in one closed block above the meals (#5069).
  assert.equal(plan.children[0].dataset.fold, "groups");
  assert.equal(plan.children[0].children[0], "Lebensmittelgruppen");
  assert.match(textOf(title), /neu/);
  // Another day drawn meanwhile: the answer is dropped.
  const before = plan.children.length;
  await run(async () => PLAN_GROUPS, { date: "2026-12-14" });
  assert.equal(plan.children.length, before);
});

// #4997: "Tag mit Plan" adds energy availability and the planned deficit as two tiles in the same grid, only where
// the plan carries them; no verdict word.
test("the plan tiles add energy availability and the planned deficit only when the plan carries them (#4997)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const ctx = extractFunctions("nutrition.js", ["nutritionPlanTiles", "nutritionPlanChangedText", "nutritionPlanDeficit"], { h, AppFormat: require("../public/format.js") });
  const base = {
    against_targets: { kcal: { value: 1210, target: 2700 }, carbs_g: { status: "below", by: 260, value: 160, target: [420, 700] }, fat_g: { status: "below", by: 36, value: 24, target: [60, 90] } },
    protein_target: { value: 60, target: 140 },
  };
  const tiles = (plan) => ctx.nutritionPlanTiles(plan).children.filter((node) => node.className === "nutrition-plan-tile").map(textOf);
  assert.equal(tiles(base).length, 4, "absent without data");
  const six = tiles({ ...base, energy_availability: { kcal_per_kg_ffm: 38, training_kcal_estimate: 600, status: "below_45" }, planned_deficit: { kcal: 300, protected: false } });
  assert.equal(six.length, 6);
  assert.equal(six[4], "Energieverfügbarkeit38 kcal/kggeplant · unter 45 · Training geschätzt");
  // #5085: the deficit the plan yields, the target's deficit plus what the plan leaves of the target (300 + 1.490).
  assert.equal(six[5], "Defizit mit Plan1.790 kcalZiel 300 kcal · kein geschützter Tag");
  const low = tiles({ ...base, energy_availability: { kcal_per_kg_ffm: 26, training_kcal_estimate: 900, status: "below_30" }, planned_deficit: { kcal: 0, protected: true, reason: { kind: "competition", in_days: 1 } } });
  assert.equal(low[4], "Energieverfügbarkeit26 kcal/kggeplant · unter 30 · Training geschätzt");
  assert.equal(low[5], "Defizit mit Plan1.490 kcalgeschützter Tag: Ziel ohne Defizit");
  // The athlete's day (#5085): 353 kcal over the whole day's target of 3.527 with a target deficit of 490 still
  // leaves 137; a plan beyond the expected total yields none and names the surplus; an unknown total names none.
  const day = (value, kcal = 490) => tiles({ ...base, against_targets: { ...base.against_targets, kcal: { value, target: 3527 } }, planned_deficit: { kcal } })[4];
  assert.equal(day(3880), "Defizit mit Plan137 kcalZiel 490 kcal · kein geschützter Tag");
  assert.equal(day(4137), "Defizit mit Plankein Defizit120 kcal Überschuss · Ziel 490 kcal · kein geschützter Tag");
  assert.equal(day(4017), "Defizit mit Plankein DefizitZiel 490 kcal · kein geschützter Tag");
  assert.equal(day(null), "Defizit mit Plan–Ziel 490 kcal · kein geschützter Tag");
  const high = tiles({ ...base, energy_availability: { kcal_per_kg_ffm: 52, training_kcal_estimate: 0, status: null } });
  assert.equal(high.length, 5);
  assert.equal(high[4], "Energieverfügbarkeit52 kcal/kggeplant · Training geschätzt");
});

// #5085: "Tag mit Plan" is one closed block: its head names the distance to the whole day's target and a target
// changed since planning; open, the row "Offene Kalorien mit Plan" stands over the tiles.
test("Tag mit Plan stands closed with the distance to the target and a changed target in its head (#5085)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const folds = [];
  const ctx = extractFunctions("nutrition.js", ["nutritionPlanFold", "nutritionPlanTiles", "nutritionPlanChangedText", "nutritionPlanDeficit"], {
    h, AppFormat: require("../public/format.js"),
    diaryFold: (key, title, hint, ...content) => { folds.push({ key, title, hint, content }); return folds.at(-1); },
    energyPlanGoal: (plan) => ({ row: plan.against_targets.kcal.value }),
  });
  const plan = (value, extra = {}) => ({ against_targets: { kcal: { value, target: 3527 } }, ...extra });
  const changed = { planned_with: { carbs_g: [440, 617] }, now: { carbs_g: [263, 439] }, fields: ["carbs_g"] };
  const over = ctx.nutritionPlanFold(plan(3880, { target_changed: changed }));
  assert.deepEqual([over.key, over.title, over.hint], ["plan", "Tag mit Plan", "353 kcal über Ziel · Ziel geändert"]);
  assert.deepEqual(over.content[0], { row: 3880 });
  assert.equal(over.content[1].getAttribute?.("aria-label") ?? over.content[1].attributes?.["aria-label"], "Tag mit Plan");
  assert.equal(ctx.nutritionPlanFold(plan(3000)).hint, "noch 527 kcal");
  assert.equal(ctx.nutritionPlanFold(plan(null, { target_changed: changed })).hint, "Ziel geändert");
});

// #5060: the evening before a long or hard session adds one line under the tiles, only where the plan carries it.
test("the plan names the dinner's carbohydrate minimum the evening before a long or hard session (#5060)", () => {
  const { h } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const ctx = extractFunctions("nutrition.js", ["nutritionPlanTiles", "nutritionPlanChangedText", "nutritionEveningText"], { h, AppFormat: require("../public/format.js") });
  const line = (evening) => ctx.nutritionPlanTiles({ evening_carbs: evening }).children.filter((node) => node.className === "nutrition-plan-evening").map(textOf);
  assert.deepEqual(line(undefined), []);
  assert.deepEqual(line({ session: "Schwellenlauf", reason: "hard", min_g: 107, carbs_g: 84 }), ["Abend vor Schwellenlauf: Abendessen ≥ 107 g KH · geplant 84 g"]);
  assert.deepEqual(line({ session: null, reason: "long", min_g: 107, carbs_g: 0 }), ["Abend vor langer Einheit: Abendessen ≥ 107 g KH · geplant 0 g"]);
  assert.deepEqual(line({ session: "", reason: "hard", min_g: null, carbs_g: null }), ["Abend vor harter Einheit: Abendessen ≥ 1,5 g/kg KH · geplant nicht bekannt"]);
});

