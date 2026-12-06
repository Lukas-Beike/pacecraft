const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, loadPublicScript, FakeElement, fakeDocument, textOf } = require("./frontend-harness.cjs");

// Composite meals and unknown values.
const MEAL_FUNCTIONS = ["nutritionNumber", "nutritionDatabaseLabel", "nutritionBasisLabel", "NUTRITION_SOURCE_LABELS", "nutritionComponentSource", "nutritionComponentDetails"];

// An element that refuses HTML, so a name can only reach the page as text.
class TextOnlyElement extends FakeElement {
  set innerHTML(_value) { throw new Error("innerHTML must not be used"); }
}

function mealSetup() {
  const document = { createElement: (tag) => new TextOnlyElement(tag) };
  const context = extractFunctions("nutrition.js", MEAL_FUNCTIONS, { document, state: {}, AppFormat: { number: (value) => String(value) } });
  return { context };
}

test("composite meal components are shown as text with unknown values and sources visible", () => {
  const { context } = mealSetup();
  const name = "<img src=x onerror=alert(1)>";
  const details = context.nutritionComponentDetails({ nutrition_basis: { kind: "composite", components: [
    { name, amount: 40, unit: "g", kcal: 150, carbs_g: 25, protein_g: null, fat_g: "", nutrition_basis: { kind: "packaging_label" } },
    { amount: null, nutrition_basis: null },
  ] } });
  const [summary, list] = details.children;
  assert.equal(textOf(summary), "Zutaten anzeigen (2)");
  const [known, unknown] = list.children.map((row) => row.children.map(textOf));
  assert.deepEqual(known, [name, "· 40 g", " · 150 kcal · Kohlenhydrate 25 g · Protein – g · Fett – g", "Verpackungsangabe"]);
  assert.deepEqual(unknown, ["Unbenannte Zutat", "· –", " · – kcal · Kohlenhydrate – g · Protein – g · Fett – g", "Quelle unbekannt"]);
  assert.equal(context.nutritionComponentDetails({ nutrition_basis: { kind: "composite", components: [] } }), null);
  assert.equal(context.nutritionComponentDetails({ nutrition_basis: { kind: "database", components: [{ name: "x" }] } }), null);
});

test("a diary component from a database product is labelled as such, an own product stays a saved product", () => {
  const { context } = mealSetup();
  const database = { kind: "local_product", amount: 50, unit: "ml", product: { name: "Haferdrink", origin: "open_food_facts", source: "open_food_facts" } };
  const own = { kind: "local_product", amount: 50, unit: "ml", product: { name: "Whey", origin: "own", source: "packaging_label" } };
  assert.equal(context.nutritionComponentSource(database), "Datenbankprodukt: Haferdrink · Open Food Facts");
  assert.equal(context.nutritionComponentSource({ ...database, product: { ...database.product, origin: "yazio" } }), "Datenbankprodukt: Haferdrink · Yazio");
  assert.equal(context.nutritionComponentSource(own), "Gespeichertes Produkt: Whey · Verpackungsangabe");
  // An estimated component names who logged the meal, not "Schätzung" (#3297).
  const estimate = { kind: "estimate", amount: 1, unit: "Portion" };
  assert.equal(context.nutritionComponentSource(estimate, "Foto"), "Foto");
  assert.equal(context.nutritionComponentSource(estimate), "Erfasst");
  const details = context.nutritionComponentDetails({ source: "coach", nutrition_basis: { kind: "composite", components: [{ name: "Pasta", nutrition_basis: estimate }] } });
  assert.match(JSON.stringify(details), /"Coach"/);
  assert.equal(context.nutritionBasisLabel(database, "Erfasst"), "Datenbankprodukt · Haferdrink (Open Food Facts) · 50 ml");
  assert.equal(context.nutritionBasisLabel(own, "Erfasst"), "Lokales Produkt · Whey (packaging_label) · 50 ml");
});

// The barcode camera of the whole script: its tracks stop when the dialog closes or the start fails.
function barcodeSetup({ playError = null } = {}) {
  const document = fakeDocument();
  document.addEventListener = () => {};
  document.getElementById = (id) => document.querySelector(`#${id}`);
  document.querySelectorAll = () => [];
  const dialog = new FakeElement("dialog");
  Object.assign(dialog, { open: false, showModal() { this.open = true; }, close() { this.open = false; this.listeners.close?.(); } });
  const video = new FakeElement("video");
  video.play = async () => { if (playError) throw playError; };
  document.nodes.set("#nutritionBarcodeDialog", dialog);
  document.nodes.set("#nutritionBarcodeVideo", video);
  const stream = { stopped: 0, getTracks() { return [{ stop: () => { stream.stopped += 1; } }]; } };
  const frames = { requested: 0, cancelled: 0 };
  const context = loadPublicScript("nutrition.js", {
    document, state: { sessionGeneration: 1 }, AppFormat: {}, AppViewRefresh: { create: () => ({}) }, api: async () => ({}),
    addEventListener() {},
    BarcodeDetector: class { async detect() { return []; } },
    navigator: { mediaDevices: { getUserMedia: async () => stream } },
    requestAnimationFrame: () => ++frames.requested,
    cancelAnimationFrame: () => { frames.cancelled += 1; },
  });
  return { context, document, dialog, video, stream, frames };
}

test("closing the barcode dialog stops the camera tracks and releases the video", async () => {
  const { context, dialog, video, stream, frames } = barcodeSetup();
  await context.scanNutritionBarcode();
  assert.equal(video.srcObject, stream);
  assert.equal(video.hidden, false);
  assert.equal(stream.stopped, 0);
  dialog.close();
  assert.equal(stream.stopped, 1);
  assert.equal(video.srcObject, null);
  assert.equal(video.hidden, true);
  assert.equal(frames.cancelled, 1);
});

test("a camera that fails to start is stopped and the manual entry is offered", async () => {
  const { context, document, video, stream } = barcodeSetup({ playError: new Error("play blocked") });
  await context.scanNutritionBarcode();
  assert.equal(stream.stopped, 1);
  assert.equal(video.srcObject, null);
  assert.equal(video.hidden, true);
  assert.equal(document.nodes.get("#nutritionBarcodeStatus").textContent, "Kamera nicht verfügbar. Gib die EAN manuell ein. (play blocked)");
});
