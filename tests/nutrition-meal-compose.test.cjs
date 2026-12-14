const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, FakeElement, fakeDocument, textOf } = require("./frontend-harness.cjs");

// #4304: "+ Mahlzeit" preselects today's type as the server types a meal without one
// (backend/nutrition/models.py meal_type_from_hour), and another day as a snack.
test("the add-meal sheet preselects the server's type for today's hour and a snack on another day", () => {
  const at = (iso, day = "2026-11-27") => extractFunctions("nutrition-templates.js", ["nutritionSelectedDay", "nutritionAddMealType"], {
    state: { data: { profile: { timezone: "UTC" } } },
    document: { querySelector: () => ({ value: day }) },
    todayIso: () => "2026-11-27",
    Date: class extends Date { constructor(...args) { super(...(args.length ? args : [iso])); } },
  }).nutritionAddMealType();
  const cases = [["04:30", "snack"], ["05:00", "breakfast"], ["10:59", "breakfast"], ["11:00", "lunch"], ["15:00", "snack"], ["18:00", "dinner"], ["22:59", "dinner"], ["23:00", "snack"]];
  for (const [clock, type] of cases) assert.equal(at(`2026-11-27T${clock}:00Z`), type, clock);
  assert.equal(at("2026-11-27T08:00:00Z", "2026-11-26"), "snack");
});

// #4610: "Schätzung hinzufügen" in "Mahlzeit zusammenstellen" sends the MCP tool's estimate component.
test("an added estimate is sent as an estimate component next to the foods", () => {
  const { nutritionEstimateComponent, nutritionComposeComponents } = extractFunctions("nutrition-templates.js", ["nutritionEstimateComponent", "nutritionComposeComponents"], {});
  const estimate = nutritionEstimateComponent(" Tomatensoße (Restaurant) ", "180", "14", "", "11");
  assert.deepEqual(JSON.parse(JSON.stringify(estimate)), { kind: "estimate", name: "Tomatensoße (Restaurant)", amount: 1, unit: "portion", kcal: 180, carbs_g: 14, protein_g: null, fat_g: 11 });
  const rows = [{ key: "food_id", id: "bls:C133000", amount: "120", unit: "g" }, { key: "estimate", component: estimate, name: estimate.name }];
  assert.deepEqual(JSON.parse(JSON.stringify(nutritionComposeComponents(rows))), [{ kind: "database", food_id: "bls:C133000", amount: 120, unit: "g" }, JSON.parse(JSON.stringify(estimate))]);
});

// #4916: batch meals. The dialog is a stub that keeps its fields and buttons; requests are recorded.
const POT = { id: "t1", name: "Chili con Carne", description: "Topf", kcal: 3330, carbs_g: 259, protein_g: 222, fat_g: 148, cooked_weight_g: 1850 };
const PLAIN = { id: "t2", name: "Overnight Oats", description: "Hafer", kcal: 520, carbs_g: 68, protein_g: 28, fat_g: 14 };
const plain = (value) => JSON.parse(JSON.stringify(value));
const named = (nodes, text) => nodes.find((node) => textOf(node) === text);

function templateHarness(names, extra = {}) {
  const sent = [];
  const dialogs = [];
  const globals = {
    document: fakeDocument(),
    todayIso: () => "2026-12-12",
    showAccessibleDialog() {},
    // A pot's dialog reads its remainder (#5000); no cook unless a test says so.
    api: async () => ({ pot: null }),
    NUTRITION_MEAL_LABELS: { breakfast: "Frühstück" },
    nutritionTemplateSend: (ui, path, body) => { sent.push([path, plain(body)]); },
    nutritionTemplateDialog(title, fields, ...buttons) {
      const form = new FakeElement("form");
      const nodes = fields.flatMap((field) => [field, ...field.descendants()]);
      form.elements = Object.fromEntries(nodes.filter((node) => node.name).map((node) => [node.name, node]));
      form.reportValidity = () => true;
      const dialog = Object.assign(new FakeElement("dialog"), { close() { dialog.closed = true; } });
      // The nodes are read when asked, so a section filled later is found too.
      const status = new FakeElement("output");
      dialogs.push({ title, form, status, get nodes() { return fields.flatMap((field) => [field, ...field.descendants()]); }, buttons, dialog });
      return { dialog, form, status };
    },
    ...extra,
  };
  const context = extractFunctions(["nutrition.js", "nutrition-meal-edit.js", "nutrition-templates.js"], names, globals);
  return { context, sent, dialogs };
}
const LOG_NAMES = ["nutritionNumber", "NUTRITION_POT_SHARES", "nutritionPotLogFields", "nutritionPotDay", "nutritionPotLine", "nutritionPotCookFields", "openNutritionTemplateLog", "nutritionTemplateDayFields", "nutritionMealTypeSelect", "nutritionTemplateMealFields", "nutritionSelectedDay", "nutritionQueuedMeal"];

const CARD_NAMES = ["nutritionNumber", "nutritionPotLines", "nutritionTemplateCard", "nutritionTemplateFlagButton", "nutritionFlagButton", "nutritionNotSuggestChip"];
const CARD_GLOBALS = { createStatusChip: (label) => Object.assign(new FakeElement("span"), { className: "status-chip", children: [label] }), messageActionButton: (icon, label) => Object.assign(new FakeElement("button"), { attributes: { "aria-label": label } }), setSaving() {} };

test("a batch meal's card names the pot and its values per 100 g, a plain meal's stays", () => {
  const { context } = templateHarness(CARD_NAMES, CARD_GLOBALS);
  const lines = (template) => context.nutritionTemplateCard(template).children.filter((node) => node.tag === "p").map(textOf);
  assert.deepEqual(lines(POT), ["Topf · 1.850 g gekocht · 3.330 kcal", "pro 100 g: 180 kcal · KH 14 g · Protein 12 g · Fett 8 g"]);
  assert.deepEqual(lines(PLAIN), ["520 kcal · KH 68,0 g · Protein 28,0 g · Fett 14,0 g"]);
});

// #4993: a saved meal has the star and the ⊘ like a product; each write ends in the usual receipt.
test("a saved meal's card has a star and a ⊘ that write through their routes and show the chip while set", async () => {
  const requests = [];
  const changed = [];
  const { context } = templateHarness(CARD_NAMES, {
    ...CARD_GLOBALS,
    api: async (path, options) => { requests.push([path, JSON.parse(options.body)]); return { change: { id: "c9" } }; },
    nutritionTemplateChanged: async (message, change) => { changed.push([message, change.id]); },
  });
  const card = context.nutritionTemplateCard(PLAIN);
  const [head] = card.children;
  const [, star, block] = head.children;
  assert.deepEqual([star.attributes["aria-label"], star.attributes["aria-pressed"]], ["Als Favorit markieren: Overnight Oats", "false"]);
  assert.deepEqual([block.attributes["aria-label"], block.attributes["aria-pressed"]], ["Nicht vorschlagen: Overnight Oats", "false"]);
  assert.equal(card.children.some((node) => node.className === "nutrition-product-marks"), false);
  await star.fire("click");
  await block.fire("click");
  assert.deepEqual(plain(requests), [["/api/nutrition/templates/favorite", { id: "t2", value: true }], ["/api/nutrition/templates/not-suggest", { id: "t2", value: true }]]);
  assert.deepEqual(plain(changed), [["„Overnight Oats“ ist Favorit.", "c9"], ["„Overnight Oats“ wird nicht vorgeschlagen.", "c9"]]);
  assert.deepEqual([star.attributes["aria-pressed"], block.attributes["aria-pressed"]], ["true", "true"]);
  const set = context.nutritionTemplateCard({ ...PLAIN, favorite: true, not_suggest: true });
  assert.deepEqual(plain(set.children[0].children.slice(1).map((button) => button.attributes["aria-pressed"])), ["true", "true"]);
  assert.equal(textOf(set.children.find((node) => node.className === "nutrition-product-marks")), "nicht vorschlagen");
});

// #4993: "Als Mahlzeit speichern" on a draft opens the composer with the draft's foods and amounts and its name.
test("a draft's components become the composer's rows and its save sends them as the existing template save does", async () => {
  const components = [
    { index: 0, kind: "local_product", name: "Skyr", amount: 200, unit: "g", kcal: 126, nutrition_basis: { kind: "local_product", product: { id: "p1", name: "Skyr" } } },
    { index: 1, kind: "database", name: "Haferflocken", amount: 50, unit: "g", kcal: 174, nutrition_basis: { kind: "database", food: { id: "bls:C133000", name: "Haferflocken" } } },
    { index: 2, kind: "estimate", name: "Kaffee mit Milch", amount: 1, unit: "portion", kcal: 40, carbs_g: 3, protein_g: null, fat_g: 2, nutrition_basis: { kind: "estimate" } },
  ];
  const opened = [];
  const requests = [];
  const { context } = templateHarness(["nutritionEstimateComponent", "nutritionComposeComponents", "nutritionComposeRowsOf", "openNutritionComposeFromDraft"], {
    api: async (path) => { requests.push(path); return { components }; },
    setSaving() {}, isSessionEndedError: () => false,
    openNutritionCompose: (prefill) => opened.push(prefill),
  });
  await context.openNutritionComposeFromDraft({ id: "d 1", description: "Frühstück mit Skyr" }, new FakeElement("button"));
  assert.deepEqual(requests, ["/api/nutrition/entry/components?id=d%201"]);
  const [prefill] = opened;
  assert.equal(prefill.name, "Frühstück mit Skyr");
  assert.deepEqual(plain(prefill.rows.map(({ key, id, name, unit, amount }) => ({ key, id, name, unit, amount }))), [
    { key: "product_id", id: "p1", name: "Skyr", unit: "g", amount: "200" },
    { key: "food_id", id: "bls:C133000", name: "Haferflocken", unit: "g", amount: "50" },
    { key: "estimate", name: "Kaffee mit Milch" },
  ]);
  // The rows go to the template save as the composer sends any: ids and amounts, an estimate with its own values.
  assert.deepEqual(plain(context.nutritionComposeComponents(prefill.rows)), [
    { kind: "local_product", product_id: "p1", amount: 200, unit: "g" },
    { kind: "database", food_id: "bls:C133000", amount: 50, unit: "g" },
    { kind: "estimate", name: "Kaffee mit Milch", amount: 1, unit: "portion", kcal: 40, carbs_g: 3, protein_g: null, fat_g: 2 },
  ]);
  // A meal marked "Menge geschätzt" keeps the mark on its estimate rows; an unmarked one has none.
  assert.equal(prefill.rows[2].uncertain, false);
  await context.openNutritionComposeFromDraft({ id: "d2", description: "Chili · 1 Portion: Topf", estimate_uncertain: true }, new FakeElement("button"));
  assert.equal(opened[1].rows[2].uncertain, true);
  assert.equal(opened[1].rows[0].uncertain, undefined);
  // A saved meal's draft takes the saved meal's name, the part before the dot.
  assert.equal(opened[1].name, "Chili");
  // An estimate without energy stays unknown, never 0.
  const unknown = context.nutritionComposeRowsOf([{ kind: "estimate", name: "Soße", amount: 1, unit: "portion", kcal: null, carbs_g: 4, protein_g: null, fat_g: null, nutrition_basis: { kind: "estimate" } }]);
  assert.equal(unknown[0].component.kcal, null);
  assert.equal(unknown[0].component.carbs_g, 4);
});

test("the composer opens with the prefilled name and rows and a draft that cannot be read says so", async () => {
  const { context, dialogs, sent } = templateHarness(["nutritionNumber", "nutritionPotWeightField", "nutritionTemplateDayFields", "nutritionMealTypeSelect", "nutritionTemplateMealFields", "nutritionSelectedDay", "nutritionComposeRow", "nutritionComposeEstimateRow", "nutritionQueuedMeal", "nutritionEstimateComponent", "nutritionComposeComponents", "openNutritionCompose", "searchNutritionCompose"], {
    api: async () => ({}), isSessionEndedError: () => false, messageActionButton: CARD_GLOBALS.messageActionButton, createStatusChip: CARD_GLOBALS.createStatusChip,
  });
  context.openNutritionCompose({ name: "Quarkfrühstück", rows: [{ key: "product_id", id: "p1", name: "Quark", unit: "g", amount: "250" }] });
  const { form, nodes } = dialogs[0];
  assert.equal(form.elements.name.value, "Quarkfrühstück");
  assert.deepEqual(plain(nodes.filter((node) => node.tag === "li").map((row) => textOf(row))), ["Quarkg"]);
  assert.equal(nodes.find((node) => node.tag === "input" && node.type === "number").value, "250");
  // A prefilled estimate without energy is refused in the composer; nothing is sent.
  const soup = context.nutritionEstimateComponent("Soße", "", "4", "", "");
  context.openNutritionCompose({ name: "Suppe", rows: [{ key: "estimate", component: soup, name: "Soße", uncertain: false }] });
  const [keep] = dialogs[1].buttons;
  keep.fire("click");
  assert.equal(dialogs[1].status.textContent, "„Soße“ hat keine kcal.");
  assert.equal(sent.length, 0);
  const status = new FakeElement("output");
  const failing = templateHarness(["openNutritionComposeFromDraft"], {
    api: async () => { throw new Error("weg"); }, setSaving() {}, isSessionEndedError: () => false, nutritionTemplateStatus: () => status,
  });
  await failing.context.openNutritionComposeFromDraft({ id: "d1", description: "x" }, new FakeElement("button"));
  assert.equal(status.textContent, "Mahlzeit konnte nicht geladen werden: weg");
});

test("the batch log dialog asks for grams, fills them from a chip and sends cooked_g", () => {
  const { context, sent, dialogs } = templateHarness(LOG_NAMES);
  context.openNutritionTemplateLog(POT);
  const { form, nodes } = dialogs[0];
  const label = (text) => nodes.find((node) => node.tag === "label" && textOf(node).startsWith(text));
  assert.ok(label("Menge (g)"));
  assert.equal(label("Portionen"), undefined);
  const chips = nodes.filter((node) => node.className === "chip");
  assert.deepEqual(plain(chips.map(textOf)), ["¼ · 463 g", "⅓ · 617 g", "½ · 925 g", "Alles · 1.850 g"]);
  const radios = nodes.filter((node) => node.name === "pot_share");
  const grams = form.elements.cooked_g;
  // The pot's cook line comes first; the line of the typed grams is the last paragraph.
  const live = nodes.findLast((node) => node.tag === "p");
  // A radio group checks one chip; the fake has no groups.
  const press = (radio) => { for (const other of radios) other.checked = other === radio; form.fire("input", { target: radio }); };
  const type = (value) => { grams.value = value; form.fire("input", { target: grams }); };
  press(radios[2]);
  assert.equal(grams.value, "925");
  assert.deepEqual(plain(radios.map((radio) => radio.checked)), [false, false, true, false]);
  type("350");
  assert.deepEqual(plain(radios.map((radio) => radio.checked)), [false, false, false, false]);
  assert.equal(textOf(live), "630 kcal · KH 49 g · Protein 42 g · Fett 28 g");
  // A typed amount that equals a chip does not check it; a checked chip stays while the amount is its own.
  type("925");
  assert.equal(radios[2].checked, false);
  press(radios[0]);
  type("463");
  assert.equal(radios[0].checked, true);
  // #5000: a chosen chip is sent as its share, so the server takes it of this cook's own weight.
  form.fire("submit");
  type("");
  assert.equal(textOf(live), "");
  type("350");
  form.fire("submit");
  assert.deepEqual(sent, [
    ["/api/nutrition/templates/log", { id: "t1", portions: 0.25, meal_date: "2026-12-12" }],
    ["/api/nutrition/templates/log", { id: "t1", cooked_g: 350, meal_date: "2026-12-12" }],
  ]);
});

// #5000: under a pot's title, what is left of its cook and "Heute gekocht".
test("a pot's dialog shows its remainder, or no cook, and cooks it today with the typed weight", async () => {
  const reads = [];
  const answers = [{ pot: { name: "Chili con Carne", remaining_g: 900, cooked_weight_g: 2400, planned_g: 450, use_by: "2026-12-17" } }, { pot: { remaining_g: 1850, cooked_weight_g: 1850, planned_g: 0, use_by: "2026-12-14" } }, { pot: null }];
  const api = async (path) => { reads.push(path); return answers.shift(); };
  const { context, sent, dialogs } = templateHarness(LOG_NAMES, { api });
  const open = async (template) => {
    context.openNutritionTemplateLog(template);
    await new Promise((resolve) => setImmediate(resolve));
    const { nodes, form } = dialogs.at(-1);
    return { form, nodes, line: nodes.find((node) => node.tag === "p"), cook: named(nodes, "Heute gekocht") };
  };
  let dialog = await open(POT);
  assert.equal(textOf(dialog.line), "Rest 900 g von 2.400 g · verplant 450 g · haltbar bis Do. 17.12.");
  assert.deepEqual(reads, ["/api/nutrition/pot-cook?id=t1"]);
  // Nothing planned leaves "verplant" out; no pot found reads as no cook.
  dialog = await open(POT);
  assert.equal(textOf(dialog.line), "Rest 1.850 g von 1.850 g · haltbar bis Mo. 14.12.");
  dialog = await open(POT);
  assert.equal(textOf(dialog.line), "Kein Kochtag eingetragen.");
  // The weight field starts at the saved cooked weight; the button sends it, Enter does the same.
  const weight = dialog.form.elements.pot_cooked_g;
  assert.equal(weight.value, 1850);
  dialog.cook.fire("click");
  weight.value = "1790.5";
  weight.fire("keydown", { key: "Enter" });
  weight.fire("keydown", { key: "a" });
  weight.value = "0";
  dialog.cook.fire("click");
  weight.value = "";
  dialog.cook.fire("click");
  assert.deepEqual(sent, [
    ["/api/nutrition/pot-cook", { id: "t1", cooked_weight_g: 1850 }],
    ["/api/nutrition/pot-cook", { id: "t1", cooked_weight_g: 1790.5 }],
  ]);
  assert.match(dialogs.at(-1).status.textContent, /über 0/);
  // A plain meal has neither line nor button, and reads nothing.
  reads.length = 0;
  context.openNutritionTemplateLog(PLAIN);
  assert.deepEqual([reads.length, named(dialogs.at(-1).nodes, "Heute gekocht")], [0, undefined]);
});

test("a plain meal's log dialog still sends portions", () => {
  const { context, sent, dialogs } = templateHarness(LOG_NAMES);
  context.openNutritionTemplateLog(PLAIN);
  const { form } = dialogs[0];
  assert.equal(form.elements.portions.value, 1);
  assert.equal(form.elements.cooked_g, undefined);
  form.elements.portions.value = "2";
  form.fire("submit");
  assert.deepEqual(sent, [["/api/nutrition/templates/log", { id: "t2", portions: 2, meal_date: "2026-12-12" }]]);
});

test("the pencil dialog of a batch meal edits and sends its cooked weight", () => {
  const { context, sent, dialogs } = templateHarness(["nutritionPotWeightField", "openNutritionTemplateEdit"]);
  context.openNutritionTemplateEdit(POT);
  const { form } = dialogs[0];
  assert.equal(form.elements.cooked_weight_g.value, 1850);
  form.elements.name.value = "Chili";
  form.elements.description.value = "Topf";
  form.elements.cooked_weight_g.value = "1900";
  form.fire("submit");
  context.openNutritionTemplateEdit(PLAIN);
  assert.equal(dialogs[1].form.elements.cooked_weight_g, undefined);
  dialogs[1].form.elements.name.value = "Oats";
  dialogs[1].form.elements.description.value = "Hafer";
  dialogs[1].form.fire("submit");
  assert.deepEqual(sent, [
    ["/api/nutrition/templates", { id: "t1", name: "Chili", description: "Topf", cooked_weight_g: 1900 }],
    ["/api/nutrition/templates", { id: "t2", name: "Oats", description: "Hafer" }],
  ]);
});

test("a weighed pot is saved as a pot and not logged directly from the compose dialog", async () => {
  const api = async () => ({ foods: [{ id: "bls:C1", name: "Reis", basis_unit: "g", basis_amount: 100 }] });
  const { context, sent, dialogs } = templateHarness(["nutritionNumber", "nutritionPotWeightField", "nutritionTemplateDayFields", "nutritionMealTypeSelect", "nutritionTemplateMealFields", "nutritionSelectedDay", "nutritionComposeRow", "nutritionComposeEstimateRow", "nutritionComposeComponents", "nutritionOnlineLookup", "nutritionSearchSections", "NUTRITION_SOURCE_NAMES", "searchNutritionCompose", "openNutritionCompose"], {
    api, isSessionEndedError: () => false, normalizeNutritionProduct: (food) => food, NUTRITION_MEAL_UNITS: new Set(["g"]), NUTRITION_FOOD_ID: /^(\w+):/, NUTRITION_FOOD_ORIGINS: { bls: "BLS" }, nutritionDatabaseLabel: () => "",
  });
  context.openNutritionCompose();
  const { form, nodes, buttons: [keep, log] } = dialogs[0];
  assert.deepEqual([keep.textContent, Boolean(log.hidden)], ["Als Mahlzeit speichern", false]);
  form.elements.name.value = "Chili";
  form.elements.query.value = "Reis";
  named(nodes, "Suchen").fire("click");
  await new Promise((resolve) => setImmediate(resolve));
  // "Online suchen" is no result; the own product is the pick.
  dialogs[0].nodes.find((node) => node.className === "swap-result").fire("click");
  const weight = form.elements.cooked_weight_g;
  weight.value = "1850";
  weight.fire("input");
  assert.equal(keep.textContent, "Als Topf speichern");
  assert.equal(log.hidden, true);
  keep.fire("click");
  weight.value = "";
  weight.fire("input");
  assert.equal(keep.textContent, "Als Mahlzeit speichern");
  assert.equal(log.hidden, false);
  keep.fire("click");
  assert.equal(sent.length, 2);
  assert.deepEqual(sent[0][1], { name: "Chili", description: "Reis", components: [{ kind: "database", food_id: "bls:C1", amount: 100, unit: "g" }], cooked_weight_g: 1850 });
  assert.equal("cooked_weight_g" in sent[1][1], false);
});

// #4951: a keyword search shows the own products and "Online suchen"; the databases are asked only by the tap.
const OWN = { id: "p1", name: "Skyr natur", basis_unit: "g", basis_amount: 100, kcal: 63 };
const ONLINE = [
  { id: "off:1", name: "Skyr Natur", brand: "Arla", basis_unit: "g", basis_amount: 100 },
  { id: "bls:C1", name: "Skyr, isländisch", basis_unit: "g", basis_amount: 100 },
  { id: "yazio:1", name: "Skyr Vanille", basis_unit: "g", basis_amount: 100 },
  { id: "off:2", name: "Skyr in Portionen", basis_unit: "stk", basis_amount: 1 },
];
const SEARCH_GLOBALS = { isSessionEndedError: () => false, normalizeNutritionProduct: (food) => food, NUTRITION_MEAL_UNITS: new Set(["g", "ml", "portion"]), NUTRITION_FOOD_ID: /^(bls|off|yazio):/, NUTRITION_FOOD_ORIGINS: { bls: "BLS", off: "Open Food Facts", yazio: "Yazio" }, nutritionDatabaseLabel: () => "" };
const heading = (node) => node.descendants().filter((child) => child.tag === "h3").map(textOf);
const labels = (node) => node.descendants().filter((child) => child.className === "swap-result").map(textOf);

test("the add-meal search lists the own products and asks the online databases only after the tap", async () => {
  const calls = [];
  const answers = { online: { foods: ONLINE, failed_sources: ["yazio"] } };
  const api = async (path, options) => {
    if (path.endsWith("/templates")) return { templates: [] };
    const body = JSON.parse(options.body);
    calls.push(body);
    return body.online ? answers.online : { foods: [OWN], local: true };
  };
  const { context, dialogs } = templateHarness(["nutritionNumber", "NUTRITION_ADD_TYPES", "nutritionSelectedDay", "nutritionComposeRow", "nutritionOnlineLookup", "nutritionSearchSections", "NUTRITION_SOURCE_NAMES", "searchNutritionCompose", "openNutritionAddMeal"], { ...SEARCH_GLOBALS, api, nutritionAddMealType: () => "snack" });
  await context.openNutritionAddMeal();
  const { form, nodes } = dialogs[0];
  form.elements.query.value = " Skyr ";
  named(nodes, "Suchen").fire("click");
  await new Promise((resolve) => setImmediate(resolve));
  // The first search is a plain one: own products, the button and no request to a database.
  assert.deepEqual(calls, [{ query: "Skyr" }]);
  const sections = nodes.find((node) => node.className === "swap-sections");
  assert.deepEqual(heading(sections), ["Deine Produkte"]);
  assert.deepEqual(labels(sections), ["Skyr naturEigenes Produkt"]);
  const ask = named(sections.descendants(), "Online suchen");
  assert.ok(ask);
  // The term is the one searched, not what the field holds by the tap.
  form.elements.query.value = "Quark";
  await ask.fire("click");
  assert.deepEqual(calls, [{ query: "Skyr" }, { query: "Skyr", online: true }]);
  assert.deepEqual(heading(sections), ["Deine Produkte", "Online-Datenbanken"]);
  // Each hit names its source; a food counted in another unit is not offered.
  assert.deepEqual(labels(sections).slice(1), ["Arla · Skyr NaturOpen Food Facts", "Skyr, isländischBLS", "Skyr VanilleYazio"]);
  assert.equal(textOf(dialogs[0].status), "Yazio nicht erreichbar.");
});

test("a pending online search no longer touches the status after a new search or a pick, and shows the hints", async () => {
  const pending = [];
  const api = async (path, options) => {
    if (path.endsWith("/templates")) return { templates: [] };
    const body = JSON.parse(options.body);
    if (!body.online) return { foods: [OWN], local: true };
    return new Promise((resolve) => { pending.push(resolve); });
  };
  const { context, dialogs } = templateHarness(["nutritionNumber", "nutritionPotWeightField", "nutritionTemplateDayFields", "nutritionMealTypeSelect", "nutritionTemplateMealFields", "nutritionSelectedDay", "nutritionComposeRow", "nutritionComposeEstimateRow", "nutritionComposeComponents", "nutritionOnlineLookup", "nutritionSearchSections", "NUTRITION_SOURCE_NAMES", "searchNutritionCompose", "openNutritionCompose"], { ...SEARCH_GLOBALS, api });
  context.openNutritionCompose();
  const { form, nodes, status } = dialogs[0];
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  const search = async () => { form.elements.query.value = "Skyr"; named(nodes, "Suchen").fire("click"); await settle(); };
  const ask = () => named(nodes.find((node) => node.className === "swap-sections").descendants(), "Online suchen");
  const answer = { foods: ONLINE, failed_sources: ["yazio"], failed_reasons: { yazio: "food_database_auth_failed" }, hints: ["Yazio-Zugangsdaten prüfen."] };
  // A second search while the first online request is pending: the old answer is dropped.
  await search();
  ask().fire("click");
  await search();
  pending[0](answer);
  await settle();
  assert.equal(textOf(status), "");
  assert.deepEqual(labels(nodes.find((node) => node.className === "swap-sections")), ["Skyr naturEigenes Produkt"]);
  // The answer of a current request shows its hint, and a rejected login is no "nicht erreichbar".
  ask().fire("click");
  pending[1](answer);
  await settle();
  assert.equal(textOf(status), "Yazio-Zugangsdaten prüfen.");
  // A pick while a request is pending also makes it stale.
  await search();
  ask().fire("click");
  nodes.find((node) => node.className === "swap-sections").descendants().find((node) => node.className === "swap-result").fire("click");
  pending[2]({ ...answer, failed_sources: ["open_food_facts"], failed_reasons: {}, hints: [] });
  await settle();
  assert.equal(textOf(status).includes("nicht erreichbar"), false);
});

test("the meal swap keeps its unit filter in both sections and names a failed source", async () => {
  const calls = [];
  const nodes = { query: { value: "Skyr" }, results: new FakeElement("div"), swapStatus: new FakeElement("output") };
  const row = { unit: "g", originalUnit: "g" };
  const api = async (path, options) => {
    const body = JSON.parse(options.body);
    calls.push(body);
    return body.online ? { foods: ONLINE, failed_sources: ["open_food_facts"] } : { foods: [OWN, { ...OWN, id: "p2", basis_unit: "ml" }] };
  };
  const { searchNutritionMealSwap } = extractFunctions("nutrition-meal-edit.js", ["nutritionOnlineLookup", "nutritionSearchSections", "searchNutritionMealSwap"], {
    ...SEARCH_GLOBALS, api, document: fakeDocument(), state: { sessionGeneration: 1 }, nutritionMealEdit: { swapRow: row, generation: 1, searchSequence: 0 },
    nutritionMealEditNodes: () => nodes, nutritionMealSwapResult: (swapRow, food) => { const item = new FakeElement("li"); item.className = "swap-result"; item.textContent = food.id; return item; },
    NUTRITION_SOURCE_NAMES: { open_food_facts: "Open Food Facts" },
  });
  await searchNutritionMealSwap();
  assert.deepEqual([calls, labels(nodes.results)], [[{ query: "Skyr" }], ["p1"]]);
  await named(nodes.results.descendants(), "Online suchen").fire("click");
  assert.deepEqual(calls[1], { query: "Skyr", online: true });
  assert.deepEqual(labels(nodes.results), ["p1", "off:1", "bls:C1", "yazio:1"]);
  assert.equal(nodes.swapStatus.textContent, "Open Food Facts nicht erreichbar.");
});

test("the one-tap log of a saved meal opens the batch dialog for a pot and logs a plain meal at once", async () => {
  const opened = [];
  const { context, sent, dialogs } = templateHarness(["NUTRITION_ADD_TYPES", "nutritionSelectedDay", "nutritionQueuedMeal", "nutritionComposeRow", "searchNutritionCompose", "openNutritionAddMeal"], {
    api: async () => ({ templates: [POT, PLAIN] }), isSessionEndedError: () => false, nutritionAddMealType: () => "lunch",
    openNutritionTemplateLog: (template, mealType) => opened.push([template.id, mealType]),
  });
  await context.openNutritionAddMeal();
  const { nodes, dialog } = dialogs[0];
  named(nodes, "Chili con Carne").fire("click");
  assert.deepEqual([opened.length, sent.length, dialog.closed], [1, 0, true]);
  assert.equal(opened[0][0], "t1");
  named(nodes, "Overnight Oats").fire("click");
  assert.deepEqual(sent, [["/api/nutrition/templates/log", { id: "t2", portions: 1, meal_date: "2026-12-12", meal_type: dialogs[0].form.elements.meal_type.value }]]);
  assert.equal(opened.length, 1);
});

// #5002: the sheet counts a checked row's package remainder itself, so a check made offline shows it at once.
test("a checked row with a package size leaves the rest of its whole packages", () => {
  const { nutritionShoppingLeftover: left } = extractFunctions("nutrition-templates.js", ["nutritionShoppingLeftover"], {});
  const row = { key: "k", name: "Haferflocken", amount: 480, unit: "g", package_size: { amount: 500, unit: "g" }, checked: true, bought: 480 };
  assert.deepEqual(JSON.parse(JSON.stringify(left(row))), { key: "k", name: "Haferflocken", amount: 20, unit: "g" });
  // Bought 480 g, 900 g planned now: open, so no remainder; unchecked or without a package size neither.
  assert.equal(left({ ...row, amount: 900, checked: false }), null);
  assert.equal(left({ ...row, package_size: null }), null);
  // Whole packages used up exactly leave nothing.
  assert.equal(left({ ...row, amount: 500, bought: 500 }), null);
});
