const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { extractFunctions, fakeDocument, textOf } = require("./frontend-harness.cjs");

// #4585: the "Offen" card on the calendar overview, from the briefing read.
function offen(api = () => Promise.reject(new Error("offline"))) {
  const document = fakeDocument();
  const fakeQuery = document.querySelector;
  // The open "…" menu, when a test puts one there.
  const menu = { open: false };
  document.querySelector = (selector) => {
    if (selector !== ".unit-action-menu:popover-open") return fakeQuery(selector);
    return menu.open ? menu : null;
  };
  const timers = [];
  const saves = [];
  const state = { sessionGeneration: 1, data: {} };
  const names = ["OFFEN_ROWS", "OFFEN_PLACES", "offenRows", "offenCard", "renderOffenPlaces", "offenSequence", "offenAnswer", "refreshOffen", "OFFEN_UNKNOWN", "renderedOffen", "deferredOffen", "offenMenuOpen", "releaseOffen", "renderOffen"];
  const context = extractFunctions("plan-views.js", names, {
    document, state, api, $: (selector) => document.querySelector(selector),
    setTimeout: (callback) => timers.push(callback), scheduleStateSnapshotSave: () => saves.push("save"),
  });
  // Runs the waiting polls once, as the timer would.
  const tick = () => timers.splice(0).forEach((callback) => callback());
  return { context, state, root: document.querySelector("#planOffen"), menu, tick, saves, timers };
}

// vm contexts have their own Array/Object prototypes; normalise before deep comparison.
const plain = (value) => JSON.parse(JSON.stringify(value));
const open = (count, screen, extra = {}) => ({ status: "ok", count, samples: [], read: "x", screen, ...extra });
const briefing = {
  items: {
    sessions_without_feedback: open(3, "#plan/overview"),
    session_analysis: { status: "not_covered", reason: "none" },
    missed_units: open(1, "#plan/overview"),
    moved_units: open(1, "#plan/overview"),
    threshold_offers: open(0, "#more/profile"),
    stale_thresholds: open(1, "#more/profile"),
    infection_hint: { status: "unavailable" },
    sync_conflicts: open(0, "#plan/overview"),
    failed_jobs: open(2, "#more/connections"),
    units_not_pushed: open(4, "#plan/overview"),
    incomplete_products: open(50, "#nutrition/products", { at_least: true }),
    maintenance_due: open(1, "#more/equipment"),
  },
};

test("a row is a group of open kinds with the summed count and the screen of its first open kind", () => {
  const { context } = offen();
  assert.deepEqual(plain(context.offenRows(briefing)), [
    { label: "Einheiten ohne Feedback", warn: false, href: "#plan/overview", count: "3" },
    { label: "Verpasst oder verschoben", warn: true, href: "#plan/overview", count: "2" },
    { label: "Konflikte und Fehler", warn: true, href: "#more/connections", count: "2" },
    { label: "Nicht gesendet (14 Tage)", warn: false, href: "#plan/overview", count: "4" },
  ]);
});

test("a kind that is zero, not covered or unavailable adds no row, and an unknown screen no link", () => {
  const { context } = offen();
  assert.deepEqual(plain(context.offenRows(null)), []);
  assert.deepEqual(plain(context.offenRows({ items: { infection_hint: { status: "unavailable" }, session_analysis: { status: "not_covered" }, missed_units: open(0, "#plan/overview"), moved_units: open(1, "javascript:alert(1)") } })), []);
});

// #4834: the other kinds show their own row at the top of the screen that owns them, only when open.
test("nutrition, threshold and maintenance rows sit in their screens' slots and the calendar card keeps sessions only", () => {
  const { context } = offen();
  context.renderOffen(briefing);
  const document = context.document;
  const rows = (selector) => document.querySelector(selector).children.flatMap((card) => card.descendants().filter((node) => node.tag === "a").map((link) => [link.href, textOf(link).replace("›", "")]));
  assert.deepEqual(rows("#nutritionOffen"), [["#nutrition/products", "Unvollständige Produkte50+"]]);
  assert.deepEqual(rows("#analysisOffen"), [["#more/profile", "Schwellenwerte1"]]);
  assert.deepEqual(rows("#equipmentOffen"), [["#more/equipment", "Wartung fällig1"]]);
  context.renderOffen({ items: { missed_units: open(1, "#plan/overview") } });
  for (const selector of ["#nutritionOffen", "#analysisOffen", "#equipmentOffen"]) assert.equal(document.querySelector(selector).children.length, 0);
});

test("the card lists the rows as links and leaves nothing behind without a row", () => {
  const { context, root } = offen();
  context.renderOffen(briefing);
  const card = root.children[0];
  assert.equal(card.attributes["aria-labelledby"], "planOffenTitle");
  const links = card.descendants().filter((node) => node.tag === "a");
  assert.deepEqual(links.map((link) => [link.href, textOf(link).replace("›", "")]), [
    ["#plan/overview", "Einheiten ohne Feedback3"],
    ["#plan/overview", "Verpasst oder verschoben2"],
    ["#more/connections", "Konflikte und Fehler2"],
    ["#plan/overview", "Nicht gesendet (14 Tage)4"],
  ]);
  context.renderOffen({ items: {} });
  assert.equal(root.children.length, 0);
});

test("the read shows the latest answer only and a failed read keeps the card", async () => {
  const pending = [];
  const { context, state, root } = offen((path) => { assert.equal(path, "/api/briefing"); return new Promise((resolve, reject) => pending.push({ resolve, reject })); });
  const [first, second, third] = [context.refreshOffen(), context.refreshOffen(), context.refreshOffen()];
  pending[2].resolve(briefing);
  await third;
  assert.equal(root.children[0].descendants().filter((node) => node.tag === "a").length, 4);
  // An older answer arrives late, and a failed one: neither changes the card.
  pending[0].resolve({ items: {} });
  pending[1].reject(new Error("offline"));
  await Promise.all([first, second]);
  assert.equal(root.children[0].descendants().filter((node) => node.tag === "a").length, 4);
  // After a new session the answer of the old one is dropped.
  const last = context.refreshOffen();
  state.sessionGeneration += 1;
  pending[3].resolve({ items: {} });
  await last;
  assert.equal(root.children.length, 1);
});

test("an answer is kept in the shown data for the device snapshot", async () => {
  const { context, state, saves } = offen(() => Promise.resolve(briefing));
  await context.refreshOffen();
  assert.equal(state.data.briefing, briefing);
  assert.deepEqual(saves, ["save"]);
});

test("a failed first read gives the reserved slot up, a failed later one keeps the card", async () => {
  const { context, root } = offen();
  context.renderOffen(undefined);
  assert.equal(root.className, "offen-slot");
  await context.refreshOffen();
  assert.equal(root.className, "");
  const later = offen();
  later.context.renderOffen(briefing);
  await later.context.refreshOffen();
  assert.equal(later.root.children.length, 1);
});

// The slot is reserved (CSS class) while the answer is unknown and while it holds the card, so the answer
// fills it in place; only "nothing open" gives it up.
test("the slot is reserved before the answer, filled in place by it and given up when nothing is open", () => {
  const { context, root } = offen();
  context.renderOffen(undefined);
  assert.deepEqual([root.className, root.children.length], ["offen-slot", 0]);
  context.renderOffen(briefing);
  assert.deepEqual([root.className, root.children.length], ["offen-slot", 1]);
  context.renderOffen({ items: { missed_units: open(0, "#plan/overview") } });
  assert.deepEqual([root.className, root.children.length], ["", 0]);
});

// A "…" menu is positioned once, under its button: nothing above it changes its height while it is open.
test("an open menu keeps the card as it is, and the change comes when the menu has closed", () => {
  const { context, root, menu, tick, timers } = offen();
  context.renderOffen(briefing);
  const card = root.children[0];
  menu.open = true;
  // The answer says nothing is open, then a smaller one: both wait, the latest is applied.
  context.renderOffen({ items: {} });
  context.renderOffen({ items: { missed_units: open(1, "#plan/overview") } });
  assert.equal(root.children[0], card);
  assert.equal(root.className, "offen-slot");
  tick();
  assert.equal(root.children[0], card);
  assert.equal(timers.length, 1);
  menu.open = false;
  tick();
  assert.notEqual(root.children[0], card);
  assert.equal(root.children[0].descendants().filter((node) => node.tag === "a").length, 1);
  assert.equal(timers.length, 0);
  // Nothing waits for a menu that opens later, and an unchanged answer never waits at all.
  menu.open = true;
  context.renderOffen({ items: { missed_units: open(1, "#plan/overview") } });
  assert.equal(timers.length, 0);
});

test("a change that is undone while the menu is open is dropped", () => {
  const { context, root, menu, tick } = offen();
  context.renderOffen(briefing);
  const card = root.children[0];
  menu.open = true;
  context.renderOffen({ items: {} });
  context.renderOffen(briefing);
  menu.open = false;
  tick();
  assert.equal(root.children[0], card);
});

// #4585: the calendar renders from the plan at once; the card comes from the shown data, or later in place.
test("the calendar's render draws the card from what is known and never reads the briefing itself", () => {
  const source = fs.readFileSync(path.join(__dirname, "..", "public", "plan-views.js"), "utf8");
  const start = source.indexOf("function renderPlanned(trainingCalendar) {");
  assert.ok(start > 0);
  assert.match(source.slice(start, start + 300), /if \(!root\) return;\s+renderOffen\(knownOffen\(\)\);/);
  assert.equal(source.match(/\/api\/briefing/g).length, 1);
});
