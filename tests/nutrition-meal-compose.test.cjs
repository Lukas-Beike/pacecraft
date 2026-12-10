const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions } = require("./frontend-harness.cjs");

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
