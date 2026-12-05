const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, fakeDocument, textOf } = require("./frontend-harness.cjs");

// #4585: the "Offen" card on the calendar overview, from the briefing read.
function offen(api = () => Promise.reject(new Error("offline"))) {
  const document = fakeDocument();
  const state = { sessionGeneration: 1 };
  const context = extractFunctions("plan-views.js", ["OFFEN_ROWS", "offenRows", "offenSequence", "refreshOffen", "renderOffen"], { document, state, api, $: (selector) => document.querySelector(selector) });
  return { context, state, root: document.querySelector("#planOffen") };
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
    energy_gaps: open(0, "#nutrition/body"),
    maintenance_due: open(1, "#more/equipment"),
  },
};

test("a row is a group of open kinds with the summed count and the screen of its first open kind", () => {
  const { context } = offen();
  assert.deepEqual(plain(context.offenRows(briefing)), [
    { label: "Einheiten ohne Feedback", warn: false, href: "#plan/overview", count: "3" },
    { label: "Verpasst oder verschoben", warn: true, href: "#plan/overview", count: "2" },
    { label: "Schwellenwerte", warn: false, href: "#more/profile", count: "1" },
    { label: "Konflikte und Fehler", warn: true, href: "#more/connections", count: "2" },
    { label: "Nicht gesendet (14 Tage)", warn: false, href: "#plan/overview", count: "4" },
    { label: "Unvollständige Produkte", warn: false, href: "#nutrition/products", count: "50+" },
    { label: "Wartung fällig", warn: false, href: "#more/equipment", count: "1" },
  ]);
});

test("a kind that is zero, not covered or unavailable adds no row, and an unknown screen no link", () => {
  const { context } = offen();
  assert.deepEqual(plain(context.offenRows(null)), []);
  assert.deepEqual(plain(context.offenRows({ items: { infection_hint: { status: "unavailable" }, session_analysis: { status: "not_covered" }, missed_units: open(0, "#plan/overview"), maintenance_due: open(1, "javascript:alert(1)") } })), []);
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
    ["#more/profile", "Schwellenwerte1"],
    ["#more/connections", "Konflikte und Fehler2"],
    ["#plan/overview", "Nicht gesendet (14 Tage)4"],
    ["#nutrition/products", "Unvollständige Produkte50+"],
    ["#more/equipment", "Wartung fällig1"],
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
  assert.equal(root.children[0].descendants().filter((node) => node.tag === "a").length, 7);
  // An older answer arrives late, and a failed one: neither changes the card.
  pending[0].resolve({ items: {} });
  pending[1].reject(new Error("offline"));
  await Promise.all([first, second]);
  assert.equal(root.children[0].descendants().filter((node) => node.tag === "a").length, 7);
  // After a new session the answer of the old one is dropped.
  const last = context.refreshOffen();
  state.sessionGeneration += 1;
  pending[3].resolve({ items: {} });
  await last;
  assert.equal(root.children.length, 1);
});
