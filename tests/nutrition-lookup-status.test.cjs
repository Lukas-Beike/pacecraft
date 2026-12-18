const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const { extractFunctions, FakeElement, fakeDocument, textOf } = require("./frontend-harness.cjs");

function harness(apiImpl) {
  const elements = {
    "#nutritionProductStatus": { textContent: "" },
    "#nutritionBarcodeStatus": { textContent: "" },
    "#nutritionBarcodeDialog": { close() {} },
  };
  const rendered = [];
  const context = extractFunctions("nutrition.js", ["nutritionProductLoadSequence", "nutritionLookupResultShown", "isCurrentNutritionProductLoad", "prepareNutritionProductLookup", "showNutritionProductLoadError", "loadNutritionProducts", "lookupNutritionProduct"], {
    state: { sessionGeneration: 1 },
    document: { querySelector: (selector) => elements[selector] || null },
    api: apiImpl,
    renderNutritionProducts: (products, options) => rendered.push([products, options]),
    renderNutritionOnlineSearch() {},
    saveNutritionProduct: async () => {},
    normalizeNutritionProduct: (product) => product,
  });
  return { context, elements, rendered };
}

test("the product list is one request for all products, and a search is passed on to the sections", async () => {
  const urls = [];
  const { context, rendered } = harness(async (url) => { urls.push(url); return { products: [{ id: "p1" }] }; });
  await context.loadNutritionProducts("");
  await context.loadNutritionProducts("hafer & co");
  assert.deepEqual(urls, ["/api/nutrition/products?scope=all&audit=1", "/api/nutrition/products?scope=all&audit=1&q=hafer%20%26%20co"]);
  assert.deepEqual(rendered.map(([, options]) => options.search), ["", "hafer & co"]);
});

const LOCAL_LOOKUP = { ok: true, source: "manual", local: true, product: { id: "p1", name: "Haferdrink" } };

test("a reload that keeps the status leaves a receipt in place (#4269)", async () => {
  const { context, elements, rendered } = harness(async () => ({ products: [] }));
  elements["#nutritionProductStatus"].textContent = "„Skyr“ zur Mahlzeit ergänzt.";
  await context.loadNutritionProducts("", { keepStatus: true });
  assert.equal(elements["#nutritionProductStatus"].textContent, "„Skyr“ zur Mahlzeit ergänzt.");
  assert.equal(rendered.length, 1);
});

test("adding a product to a meal shows its receipt without waiting for the product list (#4269)", async () => {
  // The list read scans the whole diary; the write's answer alone ends the wait.
  const nodes = {
    "#nutritionProductUseAdd": new FakeElement("button"),
    "#nutritionProductUseMeal": { value: "meal-1" },
    "#nutritionProductUseTime": { value: "08:15" },
    "#nutritionProductUseStatus": { textContent: "" },
    "#nutritionProductStatus": { textContent: "" },
  };
  const requests = [];
  const receipts = [];
  const context = extractFunctions("nutrition.js", ["nutritionOutboxEdit", "nutritionProductUseChoice", "addNutritionProductToMeal"], {
    NUTRITION_MEAL_LABELS: {},
    state: { sessionGeneration: 1 },
    document: { querySelector: (selector) => nodes[selector] || null },
    nutritionProductUseAmount: () => ({ product: { id: "p1", name: "Skyr" }, amount: "50", unit: "g" }),
    api: async (path) => { requests.push(path); return { entry: {}, change: { id: "c1" } }; },
    queuedMealPayload: (body) => body,
    saveOwnEntry: async () => { throw new Error("not a new meal"); },
    closeNutritionProductUse: () => {},
    showNutritionReceipt: (status, message) => { receipts.push(message); },
    // A list read that never answers would hold the old flow for ever.
    reloadNutritionProducts: (options) => { requests.push(["reload", options]); return new Promise(() => {}); },
    todayIso: () => "2026-11-27",
  });
  await context.addNutritionProductToMeal();
  assert.deepEqual(receipts, ["„Skyr“ zur Mahlzeit ergänzt."]);
  assert.equal(JSON.stringify(requests), JSON.stringify(["/api/nutrition/entry/add-product", ["reload", { keepStatus: true }]]));
});

test("a new meal saves the chosen time online and in the outbox; an existing meal sends none (#4741)", async () => {
  const nodes = {
    "#nutritionProductUseAdd": new FakeElement("button"),
    "#nutritionProductUseMeal": { value: "new:lunch" },
    "#nutritionProductUseTime": { value: "13:40" },
    "#nutritionProductUseStatus": { textContent: "" },
    "#nutritionProductStatus": { textContent: "" },
    "#nutritionDate": { value: "2026-11-27" },
  };
  const sent = [];
  const context = extractFunctions("nutrition.js", ["nutritionOutboxEdit", "nutritionProductUseChoice", "queuedMealPayload", "addNutritionProductToMeal"], {
    NUTRITION_MEAL_LABELS: {},
    state: { sessionGeneration: 1, data: {} },
    document: { querySelector: (selector) => nodes[selector] || null },
    nutritionProductUseAmount: () => ({ product: { id: "p1", name: "Skyr" }, amount: "50", unit: "g" }),
    nutritionClockNow: () => "07:00",
    api: async (path, options) => { sent.push([path, JSON.parse(options.body)]); return {}; },
    saveOwnEntry: async (entry) => { sent.push(["meal", entry.payload, entry.queuedPayload]); return {}; },
    closeNutritionProductUse() {},
    showNutritionReceipt() {},
    reloadNutritionProducts: async () => {},
    todayIso: () => "2026-11-27",
  });
  await context.addNutritionProductToMeal();
  // A fixed meal keeps the chosen time in both bodies.
  assert.equal(sent[0][1].meal_time, "13:40");
  assert.equal(sent[0][2].meal_time, "13:40");
  assert.equal(sent[0][1].meal_type, "lunch");
  // A snack of today whose time was emptied keeps the time of entry in the outbox only.
  nodes["#nutritionProductUseMeal"].value = "";
  nodes["#nutritionProductUseTime"].value = "";
  await context.addNutritionProductToMeal();
  assert.equal(sent[1][1].meal_time, undefined);
  assert.equal(sent[1][2].meal_time, "07:00");
  // An existing meal keeps its own time.
  nodes["#nutritionProductUseMeal"].value = "meal-1";
  nodes["#nutritionProductUseTime"].value = "13:40";
  await context.addNutritionProductToMeal();
  assert.deepEqual(sent[2], ["/api/nutrition/entry/add-product", { id: "meal-1", product_id: "p1", amount: 50, unit: "g" }]);
});

test("the time field shows only for a new meal (#4741)", () => {
  const label = { hidden: false };
  const meal = { value: "" };
  const { syncNutritionProductUseTime } = extractFunctions("nutrition.js", ["syncNutritionProductUseTime"], {
    document: { querySelector: (selector) => (selector === "#nutritionProductUseMeal" ? meal : { closest: () => label }) },
  });
  for (const [value, hidden] of [["", false], ["new:dinner", false], ["meal-7", true]]) {
    meal.value = value;
    syncNutritionProductUseTime();
    assert.equal(label.hidden, hidden, value);
  }
});

test("the time is prefilled with now only for a meal of today; a queued entry shows its stored time (#4741)", async () => {
  const nodes = {};
  const node = (selector) => (nodes[selector] ||= { value: "", textContent: "", hidden: false, closest: () => ({ hidden: false }), replaceChildren() {}, append() {}, showModal() {} });
  const day = { value: "2026-11-27" };
  nodes["#nutritionDate"] = day;
  const context = extractFunctions("nutrition.js", ["nutritionOutboxEdit", "nutritionProductForUse", "nutritionProductUseSequence", "NUTRITION_NEW_MEALS", "useNutritionProduct"], {
    document: { querySelector: node, querySelectorAll: () => [] },
    state: { sessionGeneration: 1 },
    todayIso: () => "2026-11-27",
    nutritionClockNow: () => "07:00",
    nutritionProductUnit: () => "g",
    renderNutritionProductUseSizes: () => 100,
    setSaving() {},
    syncNutritionProductUseTime() {},
    h: () => ({}),
    api: async () => ({ entries: [] }),
    nutritionMealTitle: () => "",
  });
  const time = () => nodes["#nutritionProductUseTime"].value;
  await context.useNutritionProduct({ name: "Skyr" });
  assert.equal(time(), "07:00");
  day.value = "2026-11-26";
  await context.useNutritionProduct({ name: "Skyr" });
  assert.equal(time(), "");
  await context.useNutritionProduct({ name: "Skyr" }, { payload: { meal_time: "06:20", amount: 50 } });
  assert.equal(time(), "06:20");
});

test("the prefilled time reads HH:MM in the profile's time zone (#4741)", () => {
  const { nutritionClockNow } = extractFunctions("nutrition.js", ["nutritionClockNow"], { state: { data: { profile: { timezone: "Europe/Berlin" } } } });
  assert.match(nutritionClockNow(), /^\d{2}:\d{2}$/);
});

test("a background load overtaking a search ends its searching message (Gitar on #4301)", async () => {
  let releaseSearch;
  const gate = new Promise((resolve) => { releaseSearch = resolve; });
  const { context, elements } = harness(async (url) => { if (url.includes("q=")) await gate; return { products: [] }; });
  const search = context.loadNutritionProducts("skyr");
  assert.equal(elements["#nutritionProductStatus"].textContent, "Produkte werden gesucht …");
  await context.loadNutritionProducts("", { background: true });
  releaseSearch();
  await search;
  assert.equal(elements["#nutritionProductStatus"].textContent, "Keine Produkte gefunden.");
});

test("a failed background load overtaking a search names its error (Gitar on #4301)", async () => {
  let releaseSearch;
  const gate = new Promise((resolve) => { releaseSearch = resolve; });
  const { context, elements } = harness(async (url) => {
    if (url.includes("q=")) { await gate; return { products: [] }; }
    throw new Error("Zeitüberschreitung");
  });
  const search = context.loadNutritionProducts("skyr");
  await context.loadNutritionProducts("", { background: true });
  releaseSearch();
  await search;
  assert.equal(elements["#nutritionProductStatus"].textContent, "Produktsuche fehlgeschlagen: Zeitüberschreitung");
});

test("a background state render does not clobber a fresh lookup result", async () => {
  const { context, elements, rendered } = harness(async (url) => (url.includes("/lookup") ? LOCAL_LOOKUP : { products: [] }));
  await context.lookupNutritionProduct("4006381333931");
  assert.equal(elements["#nutritionProductStatus"].textContent, "Lokales Produkt gefunden.");
  await context.loadNutritionProducts("", { background: true });
  assert.equal(elements["#nutritionProductStatus"].textContent, "Lokales Produkt gefunden.");
  assert.equal(rendered.length, 1);
});

test("a product reload started before the lookup cannot overwrite its result", async () => {
  let releaseList;
  const listGate = new Promise((resolve) => { releaseList = resolve; });
  const { context, elements, rendered } = harness(async (url) => {
    if (url.includes("/lookup")) return LOCAL_LOOKUP;
    await listGate;
    return { products: [] };
  });
  const pending = context.loadNutritionProducts("", { background: true });
  await context.lookupNutritionProduct("4006381333931");
  releaseList();
  await pending;
  assert.equal(elements["#nutritionProductStatus"].textContent, "Lokales Produkt gefunden.");
  assert.equal(rendered.length, 1);
});

test("an explicit product search still replaces the lookup result", async () => {
  const { context, elements } = harness(async (url) => (url.includes("/lookup") ? LOCAL_LOOKUP : { products: [] }));
  await context.lookupNutritionProduct("4006381333931");
  await context.loadNutritionProducts("hafer");
  assert.equal(elements["#nutritionProductStatus"].textContent, "Keine Produkte gefunden.");
  await context.loadNutritionProducts("", { background: true });
  assert.equal(elements["#nutritionProductStatus"].textContent, "Keine Produkte gefunden.");
});

test("online nutrients fill the product editor without replacing zero or local values", () => {
  const context = extractFunctions("nutrition.js", ["normalizeNutritionProduct"], { nutritionDatabaseSource: (source) => source });
  const result = context.normalizeNutritionProduct({
    source: "yazio", sugar_g: 0, per_100: { sugar_g: 5, fiber_g: 2, salt_g: null },
  });
  assert.equal(result.sugar_g, 0);
  assert.equal(result.fiber_g, 2);
  assert.equal(result.salt_g, null);
});

test("product editor follows the barcode result before the product lists", () => {
  const html = fs.readFileSync(path.join(__dirname, "../public/index.html"), "utf8");
  assert.ok(html.indexOf('id="nutritionLookupResult"') < html.indexOf('id="nutritionExtraction"'));
  assert.ok(html.indexOf('id="nutritionExtraction"') < html.indexOf('id="nutritionProducts"'));
});

// The product page: one merged list in two sections (#2267).
const LIST_FUNCTIONS = ["clearNutritionOnlineSearch", "nutritionOnlineQuery", "showNutritionProductActions", "noNutritionProductsText", "nutritionNumber", "NUTRITION_FIELD_NAMES", "NUTRITION_SOURCE_NAMES", "NUTRITION_PRODUCT_SECTIONS", "nutritionProductSectionsOpen", "nutritionProductSearchShown", "nutritionProductSectionsBeforeSearch", "nutritionIsDatabaseProduct", "nutritionMissingFields", "nutritionProductDate", "nutritionOriginText", "nutritionIncompleteMark", "NUTRITION_AUDIT_FIELDS", "nutritionAuditTexts", "nutritionRefreshAllReceipt", "nutritionSaturatedFilled", "nutritionProductSection", "nutritionUsageCount", "nutritionShortDay", "nutritionLastUseText", "nutritionProductSizes", "nutritionProductCard", "renderNutritionProducts", "nutritionProductActionButton", "appendNutritionProductActions", "nutritionFavoriteButton", "nutritionFlagButton", "nutritionNotSuggestButton", "nutritionProductMarkButtons", "nutritionGroupChip", "nutritionNotSuggestChip", "NUTRITION_FOOD_GROUPS", "normalizeNutritionProduct", "nutritionDatabaseSource", "handleNutritionRoute"];
const OWN = { id: "own-1", name: "Whey", brand: "Fixture", barcode: "4000000000017", basis_amount: 100, basis_unit: "g", origin: "own", fetched_at: null, favorite: 1, kcal: 380, carbs_g: 5, protein_g: 72, fat_g: 6, sugar_g: 2, fiber_g: 1, salt_g: 0.1, missing_fields: [] };
const FOOD = { id: "off:4006381333931", name: "Haferdrink", brand: "Beispiel", barcode: "4006381333931", basis_amount: 100, basis_unit: "ml", origin: "open_food_facts", source: "open_food_facts", fetched_at: "2026-10-01T08:00:00+00:00", favorite: 0, kcal: 46, carbs_g: 6.7, protein_g: 1, fat_g: 1.5, sugar_g: null, fiber_g: 0, salt_g: null, missing_fields: ["sugar_g", "salt_g"] };

const descendants = (node) => node.children.filter((child) => typeof child !== "string").flatMap((child) => [child, ...descendants(child)]);
const withClass = (node, name) => descendants(node).filter((child) => child.className.split(" ").includes(name));

function listContext() {
  const targets = { "#nutritionProducts": new FakeElement(), "#nutritionLookupResult": new FakeElement() };
  const document = { createElement: (tag) => new FakeElement(tag), querySelector: (selector) => targets[selector] || null };
  const context = extractFunctions("nutrition.js", LIST_FUNCTIONS, {
    document,
    AppFormat: require("../public/format.js"),
    api: async () => ({}),
    useNutritionProduct() {}, saveNutritionProduct() {}, refreshNutritionProduct() {}, deleteNutritionProduct() {}, reloadNutritionProducts() {},
    showNutritionProductError() {}, stopNutritionBarcode() {},
    NUTRITION_FOOD_ID: /^(bls|off|yazio):/, setSaving() {}, showNutritionReceipt() {},
    createStatusChip: (label) => Object.assign(new FakeElement("span"), { className: "status-chip", children: [label] }),
  });
  return { context, target: targets["#nutritionProducts"], lookup: targets["#nutritionLookupResult"] };
}

test("both sections start collapsed and name their total and their incomplete entries", () => {
  const { context, target } = listContext();
  context.renderNutritionProducts([OWN, FOOD]);
  const [favorites, all] = target.children;
  assert.deepEqual([favorites, all].map((section) => section.open), [false, false]);
  assert.deepEqual([favorites, all].map((section) => textOf(section.children[0])), ["Favoriten (1)", "Alle Produkte (1) ⚠ 1 unvollständig"]);
  assert.equal(withClass(all.children[0], "nutrition-incomplete")[0].attributes["aria-label"], "1 unvollständig");
  assert.equal(withClass(favorites.children[0], "nutrition-incomplete").length, 0);
  assert.equal(all.children[1].children.length, 1);
  assert.equal(favorites.children[1].children.length, 1);
});

test("a favorite is listed under Favoriten only and moves back when the mark is removed", () => {
  const { context, target } = listContext();
  const names = (section) => section.children[1].children.map((card) => textOf(withClass(card, "nutrition-product-head")[0].children[0]));
  context.renderNutritionProducts([OWN, FOOD]);
  assert.deepEqual([names(target.children[0]), names(target.children[1])], [["Fixture · Whey"], ["Beispiel · Haferdrink"]]);
  // A search lists the favorite under Favoriten only as well.
  context.renderNutritionProducts([OWN, FOOD], { search: "e" });
  assert.deepEqual(target.children.map((section) => textOf(section.children[0]).replace(/ ⚠.*/, "")), ["Favoriten (1)", "Alle Produkte (1)"]);
  context.renderNutritionProducts([OWN, { ...FOOD, favorite: 1 }]);
  assert.deepEqual(target.children.map((section) => textOf(section.children[0]).replace(/ ⚠.*/, "")), ["Favoriten (2)", "Alle Produkte (0)"]);
  context.renderNutritionProducts([{ ...OWN, favorite: 0 }, FOOD]);
  assert.deepEqual(target.children.map((section) => textOf(section.children[0]).replace(/ ⚠.*/, "")), ["Favoriten (0)", "Alle Produkte (2)"]);
});

test("an opened section stays open on the next render until the page is left", () => {
  const { context, target } = listContext();
  context.renderNutritionProducts([OWN, FOOD]);
  target.children[1].open = true;
  target.children[1].listeners.toggle();
  context.renderNutritionProducts([OWN, FOOD]);
  assert.deepEqual(target.children.map((section) => section.open), [false, true]);
  // #3735: a section opened just before a re-render, its toggle event not run yet, stays open.
  target.children[0].open = true;
  context.renderNutritionProducts([OWN, FOOD]);
  assert.deepEqual(target.children.map((section) => section.open), [true, true]);
  // Leaving the page closes them, though their nodes stay until the next render.
  context.handleNutritionRoute("nutrition/diary");
  context.renderNutritionProducts([OWN, FOOD]);
  assert.deepEqual(target.children.map((section) => section.open), [false, false]);
});

test("a new search opens sections with hits once, keeps toggles, and ends as before", () => {
  const { context, target } = listContext();
  context.renderNutritionProducts([FOOD], { search: "riegel" });
  assert.deepEqual(target.children.map((section) => section.open), [false, true]);
  // The athlete closes a section; a re-render of the same search keeps it closed.
  target.children[1].open = false;
  target.children[1].listeners.toggle();
  context.renderNutritionProducts([FOOD], { search: "riegel" });
  assert.deepEqual(target.children.map((section) => section.open), [false, false]);
  // Ending the search restores what was open before it.
  context.renderNutritionProducts([FOOD], { search: "riegel bar" });
  context.renderNutritionProducts([FOOD]);
  assert.deepEqual(target.children.map((section) => section.open), [false, false]);
});

test("every card shows its origin, its missing fields and the same actions and star", () => {
  const { context, target } = listContext();
  context.renderNutritionProducts([OWN, FOOD]);
  const [own] = target.children[0].children[1].children;
  const [food] = target.children[1].children[1].children;
  // An own product names where its values came from.
  assert.match(textOf(withClass(own, "nutrition-origin")[0]), /^eigen( · .+)?$/);
  assert.equal(textOf(withClass(food, "nutrition-origin")[0]), "Datenbank · Stand 01.10.2026");
  assert.equal(withClass(own, "nutrition-incomplete").length, 0);
  const missing = withClass(food, "nutrition-incomplete")[0];
  assert.equal(textOf(missing), "⚠ fehlt: Zucker, Salz");
  assert.equal(missing.attributes["aria-label"], "Unvollständig, es fehlen: Zucker, Salz");
  assert.match(textOf(food), /EAN 4006381333931 · Basis: 100 ml/);
  for (const card of [own, food]) {
    assert.deepEqual(withClass(card, "nutrition-actions")[0].children.map((button) => textOf(button) || button.attributes["aria-label"].split(":")[0]), ["Verwenden", "Produkt bearbeiten", "Aktualisieren", "Produkt löschen"]);
    // The star and the ⊘ of #4993.
    assert.equal(withClass(card, "nutrition-favorite").length, 2);
    assert.equal(withClass(card, "nutrition-not-suggest").length, 1);
  }
  assert.equal(withClass(food, "nutrition-favorite")[0].attributes["aria-pressed"], "false");
});

test("each audit finding is one prüfen line on its card, counted beside the incomplete mark (#4923)", () => {
  const { context, target } = listContext();
  const oats = { ...OWN, id: "own-2", favorite: 0, name: "Haferflocken kernig", brand: "Kölln", audit: [{ kind: "kcal_mismatch", stored: 412, computed: 352 }] };
  const skyr = { ...OWN, id: "own-3", favorite: 0, name: "Skyr natur", brand: "", audit: [{ kind: "off_drift", fields: [{ field: "protein_g", stored: 11, current: 12 }, { field: "kcal", stored: 63, current: 66 }] }] };
  const bar = { ...OWN, id: "own-4", favorite: 0, name: "Riegel Erdnuss", brand: "", audit: [{ kind: "uncertain_label", confidence: 0.62 }, { kind: "duplicate", with: { id: "off:1", name: "Spaghetti n.5", brand: "Barilla", origin: "open_food_facts" } }, { kind: "duplicate", with: { id: "own-9", name: "Riegel", brand: "", origin: "own" } }] };
  context.renderNutritionProducts([oats, skyr, bar, { ...OWN, id: "own-5", favorite: 0, audit: [] }, FOOD]);
  const all = target.children[1];
  assert.equal(textOf(all.children[0]), "Alle Produkte (5) ⚠ 1 unvollständig ⚠ 3 prüfen");
  assert.equal(withClass(all.children[0], "nutrition-incomplete")[1].attributes["aria-label"], "3 prüfen");
  const [first, second, third, fourth] = all.children[1].children;
  const lines = (card) => withClass(card, "nutrition-incomplete").map(textOf);
  assert.deepEqual(lines(first), ["⚠ prüfen: kcal passen nicht zu den Makros (412 statt 352 kcal)"]);
  assert.deepEqual(lines(second), ["⚠ prüfen: Open Food Facts nennt jetzt Protein 12,0 g statt 11,0 g, Energie 66 kcal statt 63 kcal"]);
  assert.deepEqual(lines(third), ["⚠ prüfen: Etikett unsicher gelesen (62 %), nie bearbeitet", "⚠ prüfen: doppelt mit „Barilla · Spaghetti n.5“ (Datenbank)", "⚠ prüfen: doppelt mit „Riegel“ (eigen)"]);
  assert.equal(withClass(first, "nutrition-incomplete")[0].attributes["aria-label"], "Prüfen: kcal passen nicht zu den Makros (412 statt 352 kcal)");
  assert.deepEqual(lines(fourth), []);
});

test("the refresh-all status line counts the products that differ from Open Food Facts", () => {
  const { context } = listContext();
  const run = { filled: 12, unchanged: 50, skipped: 4, failed: 0 };
  assert.equal(context.nutritionRefreshAllReceipt(run), "Alle aktualisiert: 12 ergänzt, 50 unverändert, 4 ohne EAN übersprungen, 0 fehlgeschlagen.");
  assert.equal(context.nutritionRefreshAllReceipt({ ...run, drifting: 0 }), context.nutritionRefreshAllReceipt(run));
  assert.match(context.nutritionRefreshAllReceipt({ ...run, drifting: 3 }), /0 fehlgeschlagen · 3 weichen von Open Food Facts ab\.$/);
  assert.match(context.nutritionRefreshAllReceipt({ ...run, drifting: 1 }), / · 1 weicht von Open Food Facts ab\.$/);
  // #5093: the past meals that got the refreshed saturated fat.
  assert.match(context.nutritionRefreshAllReceipt({ ...run, saturated_filled: 42 }), /0 fehlgeschlagen · Gesättigte Fettsäuren in 42 früheren Einträgen ergänzt\.$/);
  assert.equal(context.nutritionSaturatedFilled(1), "Gesättigte Fettsäuren in 1 früheren Eintrag ergänzt.");
  assert.equal(context.nutritionSaturatedFilled(0), "");
});

test("a product without a known unit cannot be used, and its date is the local day", () => {
  const { context, target } = listContext();
  // 23:30 UTC on 1 October is already 2 October in Berlin.
  const late = { ...FOOD, basis_unit: null, fetched_at: "2026-10-01T23:30:00+00:00" };
  context.renderNutritionProducts([late]);
  const [card] = target.children[1].children[1].children;
  const [use] = withClass(card, "nutrition-actions")[0].children;
  assert.equal(use.disabled, true);
  assert.match(textOf(card), /Bezugsmenge unbekannt/);
  const expected = new Date(late.fetched_at).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" });
  assert.equal(textOf(withClass(card, "nutrition-origin")[0]), `Datenbank · Stand ${expected}`);
});

test("a live lookup hit is not a stored product: it only offers saving it locally", () => {
  const { context, lookup } = listContext();
  context.renderNutritionProducts([{ id: "off:4006381333931", name: "Bio Haferdrink", brands: "Beispiel", source: "open_food_facts", local: false, per_100: { kcal: 46 } }], { local: false, targetId: "#nutritionLookupResult" });
  const [card] = lookup.children;
  assert.deepEqual(card.children.filter((child) => child.tag === "button").map(textOf), ["Lokal speichern"]);
  // The star only (#4993): it stores the food and marks it; "nicht vorschlagen" is for stored products.
  assert.deepEqual(withClass(card, "nutrition-favorite").map((button) => button.attributes["aria-label"]), ["Als Favorit markieren: Bio Haferdrink"]);
  assert.equal(withClass(card, "nutrition-not-suggest").length, 0);
  assert.equal(textOf(withClass(card, "nutrition-origin")[0]), "Datenbank");
});

test("a stored database entry keeps its id, a live hit loses it", () => {
  const { context } = listContext();
  assert.equal(context.normalizeNutritionProduct(FOOD).id, "off:4006381333931");
  const live = context.normalizeNutritionProduct({ id: "off:4006381333931", source: "open_food_facts", name: "Haferdrink" });
  assert.equal(live.id, undefined);
  assert.equal(live.external_id, "off:4006381333931");
});

// The actions behind the four buttons.
function actionContext(responses) {
  const calls = [];
  const status = new FakeElement();
  const context = extractFunctions("nutrition.js", ["nutritionIsDatabaseProduct", "reloadNutritionProducts", "showNutritionProductError", "nutritionSaturatedFilled", "refreshNutritionProduct", "deleteNutritionProduct"], {
    document: { querySelector: () => status },
    api: async (url, options) => { calls.push([url, JSON.parse(options.body)]); const response = responses[url]; if (response instanceof Error) throw response; return response || {}; },
    requestConfirmation: async (question) => { calls.push(["confirm", question]); return true; },
    showNutritionReceipt: (_status, message, change) => { status.textContent = message; status.changes = change; },
    loadNutritionProducts: async () => {},
    state: { sessionGeneration: 1 },
  });
  return { context, calls, status };
}

test("deleting a database entry removes it from the database after its own confirmation", async () => {
  const { context, calls, status } = actionContext({});
  await context.deleteNutritionProduct({ id: "off:1", name: "Haferdrink", origin: "open_food_facts" });
  assert.deepEqual(calls, [["confirm", "Der Eintrag „Haferdrink“ wird aus der Datenbank entfernt. Eigene Produkte bleiben erhalten."], ["/api/nutrition/products/database/delete", { id: "off:1", confirmed: true }]]);
  assert.equal(status.textContent, "Eintrag „Haferdrink“ aus der Datenbank entfernt.");
});

test("deleting an own product archives it at once, only the database removal asks (G-03)", async () => {
  const { context, calls } = actionContext({});
  await context.deleteNutritionProduct({ id: "own-1", name: "Whey", origin: "own" });
  assert.deepEqual(calls.map(([target]) => target), ["/api/nutrition/products/archive"]);
});

test("re-checking an own product without an EAN or BLS name names the EAN and the editor (#5099)", async () => {
  const refused = Object.assign(new Error("Keine EAN"), { reason: "nutrition_product_barcode_missing" });
  const { context, calls, status } = actionContext({ "/api/nutrition/products/database/refresh": refused });
  const button = new FakeElement("button");
  await context.refreshNutritionProduct({ id: "own-1", name: "Whey", origin: "own" }, button);
  // The server matches the BLS name; the request goes out.
  assert.deepEqual(calls, [["/api/nutrition/products/database/refresh", { id: "own-1" }]]);
  assert.equal(status.textContent, "Keine EAN und kein eindeutiger BLS-Name. EAN unter Bearbeiten eintragen.");
  assert.equal(button.disabled, false);
});

test("a logout while the list reloads leaves no receipt of a re-check or delete", async () => {
  for (const [action, product] of [["refreshNutritionProduct", { id: "off:1", name: "Haferdrink", origin: "open_food_facts" }], ["deleteNutritionProduct", { id: "own-1", name: "Whey", origin: "own" }]]) {
    const { context, status } = actionContext({});
    context.loadNutritionProducts = async () => { context.state.sessionGeneration += 1; };
    await context[action](product, new FakeElement("button"));
    assert.equal(status.textContent, "", action);
  }
});

test("a re-check shows the outcome the server reports", async () => {
  const { context, status } = actionContext({ "/api/nutrition/products/database/refresh": { ok: true, notice: "Nichts zu ergänzen." } });
  await context.refreshNutritionProduct({ id: "off:1", name: "Haferdrink", origin: "open_food_facts" }, new FakeElement("button"));
  assert.equal(status.textContent, "„Haferdrink“ aktualisiert. Nichts zu ergänzen.");
});

test("a re-check names the past entries given saturated fat, with one undo for both changes (#5093)", async () => {
  const product = { id: "p1", after_hash: "a" };
  const fill = { id: "f1", after_hash: "b" };
  const { context, status } = actionContext({ "/api/nutrition/products/database/refresh": { ok: true, change: product, saturated_filled: 14, saturated_change: fill } });
  await context.refreshNutritionProduct({ id: "off:1", name: "Haferdrink", origin: "open_food_facts" }, new FakeElement("button"));
  assert.equal(status.textContent, "„Haferdrink“ aktualisiert. Gesättigte Fettsäuren in 14 früheren Einträgen ergänzt.");
  assert.equal(JSON.stringify(status.changes), JSON.stringify([product, fill]));
});

test("a product card names its last use, or that it was never used and since when (#3444)", () => {
  const { nutritionLastUseText } = extractFunctions("nutrition.js", ["nutritionShortDay", "nutritionLastUseText"], {
    state: { data: { profile: { timezone: "Europe/Berlin" } } },
    timezoneDateKey: (_zone, value) => value.toISOString().slice(0, 10),
  });
  const today = "2026-11-17";
  assert.equal(nutritionLastUseText({ usage_count: 3, last_used: "2026-11-17" }, today), "zuletzt heute");
  assert.equal(nutritionLastUseText({ usage_count: 3, last_used: "2026-11-14" }, today), "zuletzt 14.11.");
  assert.equal(nutritionLastUseText({ usage_count: 1, last_used: "2025-12-24" }, today), "zuletzt 24.12.2025");
  assert.equal(nutritionLastUseText({ usage_count: 0, last_used: null, created_at: "2026-11-03T08:00:00+00:00" }, today), "nie genutzt · angelegt 03.11.");
  // A list read without counts shows no last use.
  assert.equal(nutritionLastUseText({ name: "Skyr" }, today), "");
});

test("a queued Frühstück whose entry is gone is retried as a new Frühstück, not a snack (#4298)", async () => {
  const meal = { value: "", closest: () => ({ hidden: true }) };
  const elements = { "#nutritionProductUseMeal": meal, "#nutritionProductUseTime": { value: "" }, "#nutritionDate": { value: "2026-11-27" }, "#nutritionProductUseAdd": {},"#nutritionProductUseStatus": { textContent: "" } };
  const sent = [];
  const context = extractFunctions("nutrition.js", ["NUTRITION_MEAL_LABELS", "nutritionOutboxEdit", "queuedMealPayload", "nutritionClockNow", "nutritionProductUseChoice", "nutritionOutboxEntryGone", "addNutritionProductToMeal"], {
    document: { querySelector: (selector) => elements[selector] },
    state: { sessionGeneration: 1, data: {} },
    todayIso: () => "2026-11-27",
    nutritionProductUseAmount: () => ({ product: { id: "p1", name: "Haferflocken" }, unit: "g", amount: "50" }),
    saveOwnEntry: async (entry) => { sent.push(entry.payload.meal_type); if (sent.length === 1) throw Object.assign(new Error("weg"), { reason: "outbox_entry_gone" }); return {}; },
    closeNutritionProductUse() {},
    reloadNutritionProducts: async () => {},
    showNutritionReceipt() {},
  });
  vm.runInContext('nutritionOutboxEdit = { payload: { meal_type: "breakfast", meal_date: "2026-11-27", amount: 50 } }', context);
  await context.addNutritionProductToMeal();
  assert.equal(meal.value, "new:breakfast");
  await context.addNutritionProductToMeal();
  assert.deepEqual(sent, ["breakfast", "breakfast"], elements["#nutritionProductUseStatus"].textContent);
});

test("a queued snack of today keeps its entry time, a queued fixed meal takes the server's type default (#4271)", () => {
  const { queuedMealPayload } = extractFunctions("nutrition.js", ["queuedMealPayload", "nutritionClockNow"], { todayIso: () => "2026-11-27", state: { data: {} } });
  assert.match(queuedMealPayload({ meal_type: "snack", meal_date: "2026-11-27" }).meal_time, /^\d{2}:\d{2}$/);
  assert.deepEqual({ ...queuedMealPayload({ meal_type: "breakfast", meal_date: "2026-11-27" }) }, { meal_type: "breakfast", meal_date: "2026-11-27" });
  assert.deepEqual({ ...queuedMealPayload({ meal_type: "snack", meal_date: "2026-11-26" }) }, { meal_type: "snack", meal_date: "2026-11-26" });
  // Adding to an existing meal sends no type and no time of its own.
  assert.equal(queuedMealPayload({ id: "7", product_id: "p" }).meal_time, undefined);
});

// "Frühere Einträge korrigieren?" (#4926).
const REPRICE_NAMES = ["NUTRITION_MEAL_LABELS", "NUTRITION_STORED_MEAL_LABELS", "NUTRITION_REPRICE_MACROS", "NUTRITION_REPRICE_LISTED", "nutritionRepriceProductId", "nutritionRepriceSigned", "nutritionRepriceText", "nutritionRepriceLines", "showNutritionReprice", "offerNutritionReprice", "runNutritionReprice"];
const REPRICE_PREVIEW = {
  product: { id: "p1", name: "Skyr natur" }, count: 14, days: 11, totals: { kcal: -84, carbs_g: 0, protein_g: 14, fat_g: 0 },
  entries: [["2026-12-10", "breakfast", 126, 120], ["2026-12-08", "snack", 63, 60], ["2026-12-05", "breakfast", 252, 240], ...Array.from({ length: 11 }, () => ["2026-11-20", "lunch", 100, 90])]
    .map(([meal_date, meal_type, kcal_before, kcal_after]) => ({ meal_date, meal_type, kcal_before, kcal_after })),
};

function repriceHarness(apiImpl = async () => ({})) {
  const nodes = {};
  const node = (selector) => (nodes[selector] ||= { textContent: "", disabled: false, open: false, children: [], replaceChildren(...items) { this.children = items; }, querySelector() { return this.list ||= { replaceChildren(...items) { this.items = items; } }; }, showModal() { this.shown = true; }, close() { this.closed = true; } });
  const receipts = [];
  const saved = new Map();
  const context = extractFunctions("nutrition.js", REPRICE_NAMES, {
    document: { querySelector: node },
    state: { sessionGeneration: 1 },
    api: apiImpl,
    h: (tag, props, ...text) => ({ tag, text: text.join("") }),
    resetEnergy() {},
    // As components.js: a busy button shows its busy label and gets its saved label back when it is idle again.
    setSaving: (button, busy) => {
      if (busy && !saved.has(button)) { saved.set(button, button.textContent); button.textContent = "Speichert…"; }
      else if (!busy && saved.has(button)) { button.textContent = saved.get(button); saved.delete(button); }
    },
    showNutritionReceipt: (status, message, change) => receipts.push([message, change]),
    reloadNutritionProducts: async () => {},
  });
  return { context, nodes, node, receipts };
}

test("the dialog names the product, the days and the signed change like the approved mockup (#4926)", () => {
  const { context, node } = repriceHarness();
  assert.equal(context.nutritionRepriceText(REPRICE_PREVIEW), "Skyr natur steckt in 14 früheren Einträgen an 11 Tagen. Mit den neuen Werten: −84 kcal, Protein +14 g.");
  assert.deepEqual(context.nutritionRepriceLines(REPRICE_PREVIEW.entries), ["10.12. · Frühstück · 126 → 120 kcal", "08.12. · Snack · 63 → 60 kcal", "05.12. · Frühstück · 252 → 240 kcal", "… 11 weitere"]);
  context.showNutritionReprice(REPRICE_PREVIEW);
  assert.equal(node("#nutritionRepriceConfirm").textContent, "14 Einträge korrigieren");
  assert.equal(node("#nutritionRepriceDialog").shown, true);
  assert.equal(node("#nutritionRepriceList").open, false);
  // One entry, one day, several macros, a change of kcal that is zero.
  const single = { product: { name: "Haferdrink" }, count: 1, days: 1, totals: { kcal: 0, carbs_g: 2.5, protein_g: -0.5, fat_g: 0 } };
  assert.equal(context.nutritionRepriceText(single), "Haferdrink steckt in 1 früheren Eintrag an 1 Tag. Mit den neuen Werten: Kohlenhydrate +2,5 g, Protein −0,5 g.");
  context.showNutritionReprice({ ...single, product: { id: "p2", name: "Haferdrink" }, entries: [] });
  assert.equal(node("#nutritionRepriceConfirm").textContent, "1 Eintrag korrigieren");
});

test("the dialog markup has the approved title, the list and both buttons, nothing preselected (#4926)", () => {
  const html = fs.readFileSync(path.join(__dirname, "../public/index.html"), "utf8");
  const dialog = /<dialog id="nutritionRepriceDialog"[\s\S]*?<\/dialog>/.exec(html)[0];
  assert.match(dialog, /<h2 id="nutritionRepriceTitle">Frühere Einträge korrigieren\?<\/h2>/);
  assert.match(dialog, /<details id="nutritionRepriceList"><summary>Betroffene Einträge<\/summary>/);
  assert.match(dialog, /<button type="submit" id="nutritionRepriceConfirm" class="secondary-button"><\/button>/);
  assert.match(dialog, /<button type="button" id="nutritionRepriceSkip" class="secondary-button">Nur das Produkt<\/button>/);
  assert.doesNotMatch(dialog, /\b(checked|selected|autofocus)\b/);
});

test("a preview with no entry or a failed one opens nothing; a confirmed run posts only the product and shows the receipt with its undo (#4926)", async () => {
  const requests = [];
  let answer = { count: 0 };
  const { context, nodes, receipts } = repriceHarness(async (url, options) => {
    requests.push([url, options?.body && JSON.parse(options.body)]);
    if (answer instanceof Error) throw answer;
    return answer;
  });
  await context.offerNutritionReprice("off:1");
  answer = new Error("offline");
  await context.offerNutritionReprice("off:1");
  assert.deepEqual(requests, [["/api/nutrition/products/reprice?id=off%3A1", undefined], ["/api/nutrition/products/reprice?id=off%3A1", undefined]]);
  assert.equal(nodes["#nutritionRepriceDialog"], undefined);
  answer = REPRICE_PREVIEW;
  await context.offerNutritionReprice("p1");
  assert.equal(nodes["#nutritionRepriceDialog"].shown, true);
  requests.length = 0;
  answer = { ok: true, count: 14, change: { id: "c1", after_hash: "h" } };
  await context.runNutritionReprice();
  assert.deepEqual(requests, [["/api/nutrition/products/reprice", { id: "p1", confirmed: true }]]);
  assert.equal(nodes["#nutritionRepriceDialog"].closed, true);
  assert.deepEqual(receipts, [["14 Einträge korrigiert.", { id: "c1", after_hash: "h" }]]);
});

test("a second correction in the same session shows its own count, not the first run's (#4926)", async () => {
  const { context, node } = repriceHarness(async () => ({ ok: true, count: 14, change: null }));
  context.showNutritionReprice(REPRICE_PREVIEW);
  await context.runNutritionReprice();
  assert.equal(node("#nutritionRepriceConfirm").textContent, "Speichert…");
  context.showNutritionReprice({ ...REPRICE_PREVIEW, count: 3, entries: REPRICE_PREVIEW.entries.slice(0, 3) });
  assert.equal(node("#nutritionRepriceConfirm").textContent, "3 Einträge korrigieren");
});

test("a failed run keeps the dialog open with the error and changes nothing else (#4926)", async () => {
  const { context, nodes, receipts } = repriceHarness(async () => { throw new Error("Die Korrektur ist zu groß."); });
  await context.runNutritionReprice();
  assert.equal(nodes["#nutritionRepriceStatus"].textContent, "Die Korrektur ist zu groß.");
  assert.equal(nodes["#nutritionRepriceDialog"]?.closed, undefined);
  assert.deepEqual(receipts, []);
});

test("only an edit that changed a value offers the correction (#4926)", () => {
  const form = (values) => ({ elements: { namedItem: (key) => (key in values ? { value: values[key] } : null) } });
  const { nutritionProductValues } = extractFunctions("nutrition.js", ["NUTRITION_FIELD_NAMES", "nutritionProductValues"]);
  const base = { kcal: "60", carbs_g: "4", protein_g: "11", fat_g: "0.3", sugar_g: "", fiber_g: "", salt_g: "", basis_amount: "100", basis_unit: "g" };
  assert.equal(nutritionProductValues(form(base)), nutritionProductValues(form({ ...base })));
  for (const key of ["kcal", "salt_g", "basis_amount", "basis_unit"]) assert.notEqual(nutritionProductValues(form({ ...base, [key]: "7" })), nutritionProductValues(form(base)), key);
  // A name or a size is no value the meals are priced from.
  assert.equal(nutritionProductValues(form({ ...base, name: "Anders", portion_amount: "30" })), nutritionProductValues(form(base)));
});

test("the product editor takes the label's saturated fat and caffeine beside sugar, fibre and salt (#4930, #5045)", () => {
  const document = fakeDocument();
  const { populateNutritionProductFields } = extractFunctions("nutrition.js", ["nutritionProductValue", "NUTRITION_FOOD_GROUPS", "populateNutritionProductFields"], { document });
  const grid = new FakeElement("div");
  const form = { elements: { namedItem: () => null }, querySelector: () => grid };
  populateNutritionProductFields(form, { sugar_g: 4, saturated_fat_g: 1.2, caffeine_mg: 32.5 });
  const fields = grid.children.map((label) => [textOf(label), label.children.find((node) => node.tag === "input")]);
  assert.deepEqual(fields.slice(0, 5).map(([text]) => text), ["Zucker (g)", "Ballaststoffe (g)", "Salz (g)", "Gesättigte Fettsäuren (g)", "Koffein (mg)"]);
  const [, saturated] = fields[3];
  assert.deepEqual([saturated.name, saturated.type, saturated.min, saturated.max, saturated.step, saturated.value], ["saturated_fat_g", "number", "0", undefined, "any", "1.2"]);
  const [, caffeine] = fields[4];
  assert.deepEqual([caffeine.name, caffeine.type, caffeine.min, caffeine.max, caffeine.value], ["caffeine_mg", "number", "0", "1000", "32.5"]);
  assert.equal(grid.children[4].dataset.productCaffeine, "");
  // Unknown stays empty, never 0.
  populateNutritionProductFields(form, {});
  assert.equal(grid.children[9].children.find((node) => node.tag === "input").value, "");
  assert.equal(grid.children[10].children.find((node) => node.tag === "input").value, "");
});

test("a product without saturated fat is not incomplete, one without sugar still is (#5045)", () => {
  const { nutritionMissingFields } = extractFunctions("nutrition.js", ["NUTRITION_FIELD_NAMES", "nutritionMissingFields"]);
  const full = { kcal: 60, carbs_g: 4, protein_g: 11, fat_g: 0.3, sugar_g: 1, fiber_g: 0, salt_g: 0.1, saturated_fat_g: null };
  const names = (product) => [...nutritionMissingFields(product)];
  assert.deepEqual(names(full), []);
  assert.deepEqual(names({ ...full, sugar_g: null }), ["Zucker"]);
  // The server's own list wins.
  assert.deepEqual(names({ ...full, missing_fields: ["salt_g"] }), ["Salz"]);
});

// #4993: the product's own food group is a select in the editor: "automatisch" (no tag) and one option per group.
test("the product editor offers the food group as a select with automatisch first and the saved tag chosen", () => {
  const { populateNutritionProductFields, NUTRITION_FOOD_GROUPS } = extractFunctions("nutrition.js", ["nutritionProductValue", "NUTRITION_FOOD_GROUPS", "populateNutritionProductFields"], { document: fakeDocument() });
  const group = (product) => {
    const grid = new FakeElement("div");
    populateNutritionProductFields({ elements: { namedItem: () => null }, querySelector: () => grid }, product);
    const label = grid.children.find((node) => node.dataset.productGroup === "");
    return { label, select: label.children.find((node) => node.tag === "select") };
  };
  const { label, select } = group({ food_group: "fish" });
  assert.equal(textOf(label.children[0]), "Lebensmittelgruppe");
  assert.equal(select.name, "food_group");
  const options = select.children.flat();
  assert.deepEqual([options[0].value, textOf(options[0])], ["", "automatisch"]);
  assert.deepEqual(options.slice(1).map((option) => [option.value, textOf(option)]), Object.entries(NUTRITION_FOOD_GROUPS));
  assert.deepEqual(options.filter((option) => option.selected).map((option) => option.value), ["fish"]);
  // Without a tag no group is chosen: the select shows "automatisch" and the save sends none.
  assert.deepEqual(group({}).select.children.flat().filter((option) => option.selected).map((option) => option.value), []);
});

// #4993: the German names are one list for the select and the chips; every group of the backend has one.
test("every food group of the backend has a German name, once", () => {
  const { NUTRITION_FOOD_GROUPS } = extractFunctions("nutrition.js", ["NUTRITION_FOOD_GROUPS"]);
  const source = fs.readFileSync(path.join(__dirname, "..", "backend", "nutrition", "food_groups.py"), "utf8");
  const groups = [...source.match(/GROUPS: Final = \(([^)]*)\)/)[1].matchAll(/"(\w+)"/g)].map((found) => found[1]);
  assert.equal(groups.length, 16);
  assert.deepEqual(Object.keys(NUTRITION_FOOD_GROUPS), groups);
  const names = Object.values(NUTRITION_FOOD_GROUPS);
  assert.equal(new Set(names).size, names.length);
  assert.ok(names.every((name) => /^\p{Lu}\p{L}+( \p{L}+)*$/u.test(name)), "plain German words, no codes");
});

// #4993: a stored product has the star and the ⊘; a search hit only the star, by its database id; the chips name
// the group and the exclusion.
function markHarness(extra = {}) {
  const sent = [];
  const receipts = [];
  const errors = [];
  const context = extractFunctions("nutrition.js", ["NUTRITION_FOOD_GROUPS", "nutritionFlagButton", "nutritionFavoriteButton", "nutritionNotSuggestButton", "nutritionProductMarkButtons", "nutritionGroupChip", "nutritionNotSuggestChip"], {
    document: fakeDocument(),
    NUTRITION_FOOD_ID: /^(bls|off|yazio):/,
    setSaving: (button, busy) => { button.disabled = busy; },
    createStatusChip: (label) => Object.assign(new FakeElement("span"), { className: "status-chip", children: [label] }),
    api: async (path, options) => { sent.push([path, JSON.parse(options.body)]); return { change: { id: "c1" } }; },
    reloadNutritionProducts: async () => {},
    showNutritionReceipt: (_status, message, change) => receipts.push([message, change.id]),
    showNutritionProductError: (prefix, error) => errors.push(`${prefix}: ${error.message}`),
    ...extra,
  });
  return { context, sent, receipts, errors };
}
const plain2 = (value) => JSON.parse(JSON.stringify(value));

test("a stored product card has a star and a ⊘ that name their state and name the product (#4993)", async () => {
  const { context, sent, receipts } = markHarness();
  const [star, block] = context.nutritionProductMarkButtons({ id: "p1", name: "Skyr", favorite: 0 }, true);
  assert.deepEqual([star.attributes["aria-label"], star.attributes["aria-pressed"], textOf(star)], ["Als Favorit markieren: Skyr", "false", "☆"]);
  assert.deepEqual([block.attributes["aria-label"], block.attributes["aria-pressed"], textOf(block)], ["Nicht vorschlagen: Skyr", "false", "⊘"]);
  await block.fire("click");
  assert.deepEqual(plain2(sent), [["/api/nutrition/products/not-suggest", { id: "p1", not_suggest: true }]]);
  assert.deepEqual(receipts, [["„Skyr“ wird nicht vorgeschlagen.", "c1"]]);
  assert.equal(block.attributes["aria-pressed"], "true");
  // Pressed again: the exclusion goes.
  await block.fire("click");
  assert.deepEqual(plain2(sent[1]), ["/api/nutrition/products/not-suggest", { id: "p1", not_suggest: false }]);
  assert.equal(receipts[1][0], "„Skyr“ wird wieder vorgeschlagen.");
  const set = context.nutritionProductMarkButtons({ id: "p1", name: "Skyr", favorite: 1, not_suggest: true }, true);
  assert.deepEqual(plain2(set.map((button) => button.attributes["aria-pressed"])), ["true", "true"]);
  assert.equal(set[0].attributes["aria-label"], "Favorit entfernen: Skyr");
});

test("a search hit that is not stored yet has the star only, which stores it by its database id (#4993)", async () => {
  const { context, sent, errors } = markHarness();
  const online = context.nutritionProductMarkButtons({ external_id: "off:4061458", name: "Räucherlachs" }, false);
  assert.equal(online.length, 1);
  assert.equal(online[0].attributes["aria-label"], "Als Favorit markieren: Räucherlachs");
  await online[0].fire("click");
  assert.deepEqual(plain2(sent), [["/api/nutrition/products/favorite", { id: "off:4061458", favorite: true }]]);
  // The card stays and shows the star set.
  assert.deepEqual([online[0].attributes["aria-pressed"], textOf(online[0]), online[0].disabled], ["true", "★", false]);
  const bls = context.nutritionProductMarkButtons({ id: "bls:T815000", name: "Lachs" }, false);
  assert.equal(bls.length, 1);
  assert.equal(context.nutritionProductMarkButtons({ name: "Ohne Datenbank" }, false).length, 0);
  // A failed write leaves the star as it was and says so.
  const failing = markHarness({ api: async () => { throw new Error("offline"); } });
  const [star] = failing.context.nutritionProductMarkButtons({ external_id: "bls:T815000", name: "Lachs" }, false);
  await star.fire("click");
  assert.equal(star.attributes["aria-pressed"], "false");
  assert.deepEqual(failing.errors, ["Favorit konnte nicht geändert werden: offline"]);
  assert.deepEqual(errors, []);
});

test("a card's chips name the group in German and the exclusion while set (#4993)", () => {
  const { context } = markHarness();
  const group = context.nutritionGroupChip("nuts_seeds");
  assert.equal(textOf(group), "Nüsse und Samen");
  assert.match(group.className, /grp-chip/);
  // Unknown, absent and the unlisted "other" show no chip.
  assert.deepEqual(["", undefined, null, "other"].map((value) => context.nutritionGroupChip(value)), [null, null, null, null]);
  const marked = context.nutritionNotSuggestChip({ not_suggest: true });
  assert.equal(textOf(marked), "nicht vorschlagen");
  assert.match(marked.className, /warning nosug-chip/);
  assert.equal(context.nutritionNotSuggestChip({}), null);
});
