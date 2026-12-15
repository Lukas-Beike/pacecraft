const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, loadPublicScript } = require("./frontend-harness.cjs");

// Loads public/state-loader.js with the real render and stubbed area renderers.
function loader(route, storage = new Map()) {
  const state = { data: null, route, sessionGeneration: 0, replaceDataOnLoad: false };
  const reloads = [];
  const stubs = ["renderAppVersion", "renderStatus", "renderProfile", "renderGarmin", "renderBodyAnalysis", "renderDiagnosticCapture", "renderSettings"];
  const context = loadPublicScript("state-loader.js", {
    ...Object.fromEntries(stubs.map((name) => [name, () => {}])),
    state,
    document: { currentScript: { src: "/state-loader.js?v=1" } },
    setTimeout,
    clearTimeout,
    localStorage: { getItem: (key) => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: (key) => storage.delete(key) },
    AppRouter: { baseRoute: () => route.split("/")[0] },
    loadNutrition: () => reloads.push(["day", state.data?.profile?.timezone]),
    reloadNutritionProducts: (options) => reloads.push(["products", state.data?.profile?.timezone, options?.background]),
  });
  return { context, reloads };
}

const data = { app: {}, messages: [], profile: { timezone: "Europe/Berlin" } };

// The diary resolves "today" in the profile's zone; before the state is in place a
// reload after local midnight would fall back to the device's zone and open the wrong day.
test("the first render reloads the open nutrition diary with the profile in place", () => {
  const { context, reloads } = loader("nutrition/diary");
  context.render(data);
  assert.deepEqual(JSON.parse(JSON.stringify(reloads)), [["day", "Europe/Berlin"]]);
});

test("the first render reloads the open product list with the profile in place", () => {
  const { context, reloads } = loader("nutrition/products");
  context.render(data);
  assert.deepEqual(JSON.parse(JSON.stringify(reloads)), [["products", "Europe/Berlin", true]]);
});

test("a render without the route reload leaves the nutrition view alone", () => {
  const { context, reloads } = loader("nutrition/diary");
  context.render(data, { reloadRoute: false });
  assert.deepEqual(reloads, []);
});

const ZONE_KEY = "coach-athlete-timezone";

test("a render remembers the athlete's zone on the device and the device data clearing removes it", () => {
  const storage = new Map();
  const { context } = loader("nutrition/diary", storage);
  context.render(data);
  assert.equal(storage.get(ZONE_KEY), "Europe/Berlin");
  context.render({ ...data, profile: { timezone: "America/New_York" } });
  assert.equal(storage.get(ZONE_KEY), "America/New_York");
  context.clearStateSnapshot();
  assert.equal(storage.has(ZONE_KEY), false);
});

// Half an hour after 23:00 UTC, the athlete's Tuesday has begun in Berlin and the browser is in UTC.
function todayAtBerlinMidnight(stored, stateData) {
  const instant = "2026-12-14T23:30:00Z";
  const context = extractFunctions(["views.js", "shared.js", "state-loader.js"], ["todayIso", "timezoneDateKey", "localDateKey", "rememberedTimezone", "TIMEZONE_KEY"], {
    state: { data: stateData },
    localStorage: { getItem: () => stored },
    Date: class extends Date { constructor(...args) { super(...(args.length ? args : [instant])); } },
  });
  return context.todayIso();
}

test("today is the remembered zone's day until the profile of this start is in place", () => {
  assert.equal(todayAtBerlinMidnight("Europe/Berlin", null), "2026-12-15");
  assert.equal(todayAtBerlinMidnight("Europe/Berlin", {}), "2026-12-15");
  assert.equal(todayAtBerlinMidnight("Europe/Berlin", { profile: { timezone: "UTC" } }), "2026-12-14");
  assert.equal(todayAtBerlinMidnight("UTC", { profile: { timezone: "Europe/Berlin" } }), "2026-12-15");
});
