const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, fakeDocument } = require("./frontend-harness.cjs");

const document = fakeDocument();
const context = extractFunctions("nutrition.js", ["nutritionTotalValue", "nutritionTotalTile", "nutritionPlanChangedText"], { document, todayIso: () => "2026-11-02", nutritionNumber: String, setValueWithUnit: (node, text) => { node.textContent = text; }, AppFormat: { number: (value) => String(value) } });

// #4994: only what the server names as moved shows.
test("the changed target names only the moved parts", () => {
  const changed = { planned_with: { kcal: 2700, carbs_g: [420, 700] }, now: { kcal: 2450, carbs_g: [418, 702] }, fields: ["kcal"] };
  assert.equal(context.nutritionPlanChangedText(changed), "Ziel geändert seit Planung: 2700 → 2450 kcal");
  changed.fields = ["carbs_g"];
  assert.equal(context.nutritionPlanChangedText(changed), "Ziel geändert seit Planung: Kohlenhydrate 420–700 → 418–702 g");
});

test("marks complete values outside a range and avoids premature low warnings", () => {
  const day = { date: "2026-11-01", total_protein_g: 100, macro_ranges: { protein_g: [153, 207] } };
  assert.equal(context.nutritionTotalTile("Protein", "protein_g", "g", day, true).className, "nutrition-total nutrition-below-range");
  day.date = "2026-11-02";
  assert.equal(context.nutritionTotalTile("Protein", "protein_g", "g", day, true).className, "nutrition-total");
  day.total_protein_g = 208;
  assert.equal(context.nutritionTotalTile("Protein", "protein_g", "g", day, true).className, "nutrition-total nutrition-above-range");
  day.total_protein_g = null;
  day.known_macro_totals = { protein_g: 300 };
  assert.equal(context.nutritionTotalTile("Protein", "protein_g", "g", day, true).className, "nutrition-total");
});
