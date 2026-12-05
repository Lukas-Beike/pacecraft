const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, fakeDocument } = require("./frontend-harness.cjs");

// Analyse › Kraft, weekly hard sets per region (#4589, M15).
function load() {
  return extractFunctions("analysis.js", ["analysisInfoId", "HARD_SET_REGIONS", "HARD_SET_WEEKS", "HARD_SETS_INFO", "hardSetMissed", "hardSetRows", "hardSetsMappingTable", "hardSetsCard", "strengthAnalysisCards"], {
    document: fakeDocument(),
    strengthSideChart: (title) => ({ title }),
    makeScrollRegionFocusable: (element) => element,
    isoWeekNumber: (weekKey) => Number(weekKey.slice(-2)),
  });
}

const zero = () => ({ legs: 0, push: 0, pull: 0, core: 0, other: 0 });
const week = (start, done = {}, planned = {}, unmapped = [], extra = {}) => ({ week_start: start, done: { ...zero(), ...done }, planned: { ...zero(), ...planned }, warmup_sets: 0, sessions_without_sets: 0, unmapped, ...extra });
const MAPPING = { legs: ["squat", "deadlift"], push: ["bench_press"], pull: ["row"], core: ["plank"], warmup_excluded: ["warm_up"] };
const SETS = {
  mapping: MAPPING,
  weeks: [
    week("2026-11-02", { legs: 12 }, { legs: 12 }),
    week("2026-11-09", { legs: 10 }, { legs: 12 }),
    week("2026-11-16", { legs: 12 }, { legs: 12 }),
    week("2026-11-23", { legs: 9, push: 8, other: 2 }, { legs: 12, push: 8, other: 5 }, ["carry"]),
    week("2026-11-30", { legs: 9, push: 8, pull: 6, core: 4, other: 2 }, { legs: 12, push: 8, pull: 9, core: 6, other: 5 }, ["carry"]),
  ],
};

const all = (node, test_) => [node, ...(node.children || []).filter((child) => typeof child !== "string").flatMap((child) => all(child, test_))].filter(test_);
const hasClass = (node, name) => String(node.className).split(" ").includes(name);

test("the card shows one row per region with done against planned and a progress bar", () => {
  const { hardSetsCard } = load();
  const card = hardSetsCard(SETS);
  const rows = all(card, (node) => node.dataset?.region);
  assert.deepEqual(rows.map((row) => row.dataset.region), ["legs", "push", "pull", "core", "other"]);
  assert.deepEqual(rows.map((row) => row.children[0].textContent), ["Beine", "Drücken", "Ziehen", "Rumpf", "Sonstige"]);
  assert.deepEqual(rows.map((row) => row.children[1].textContent), ["9 / 12", "8 / 8", "6 / 9", "4 / 6", "2"]);
  const bars = rows.map((row) => all(row, (node) => node.tag === "progress")[0]);
  assert.deepEqual(bars.map((bar) => bar && [bar.max, bar.value]), [[12, 9], [8, 8], [9, 6], [6, 4], undefined], "Sonstige has no plan and no bar");
  const colours = rows.map((row) => all(row, (node) => hasClass(node, "hs-bar"))[0]?.style["--zone-color"]);
  assert.deepEqual(colours, ["var(--orange)", "var(--accent)", "var(--orange)", "var(--orange)", undefined], "reached and not reached differ");
  assert.equal(card.dataset.hardSets, "true");
});

test("the last four weeks stand beside the row, the current one bold and missed weeks highlighted", () => {
  const { hardSetsCard } = load();
  const rows = all(hardSetsCard(SETS), (node) => node.dataset?.region);
  const legs = all(rows[0], (node) => hasClass(node, "hs-t"));
  assert.deepEqual(legs.map((cell) => cell.textContent), ["10", "12", "9", "9"]);
  assert.deepEqual(legs.map((cell) => hasClass(cell, "hs-cur")), [false, false, false, true]);
  assert.deepEqual(legs.map((cell) => hasClass(cell, "hs-miss")), [true, false, true, true]);
  const other = all(rows[4], (node) => hasClass(node, "hs-t"));
  assert.ok(other.every((cell) => !hasClass(cell, "hs-miss")), "Sonstige is never missed");
  const head = all(hardSetsCard(SETS), (node) => hasClass(node, "hs-head"))[0];
  assert.deepEqual(all(head, (node) => hasClass(node, "hs-t")).map((cell) => cell.textContent), ["9", "16", "23", "30"]);
});

test("a week with a session without a stored set list is not shown as missed", () => {
  const { hardSetsCard } = load();
  const weeks = [week("2026-11-09", { legs: 4 }, { legs: 12 }, [], { sessions_without_sets: 1 }), week("2026-11-16", { legs: 4 }, { legs: 12 }), week("2026-11-23", { legs: 4 }, { legs: 12 }, [], { planned: null }), week("2026-11-30", { legs: 4 }, { legs: 12 }, [], { planned_partial: true })];
  const [legs] = all(hardSetsCard({ mapping: MAPPING, weeks }), (node) => node.dataset?.region);
  assert.deepEqual(all(legs, (node) => hasClass(node, "hs-t")).map((cell) => hasClass(cell, "hs-miss")), [false, true, false, false], "unknown, unplanned and running weeks are not missed");
});

test("a plan without sessions still shows the card, the side charts need sessions", () => {
  const { strengthAnalysisCards } = load();
  const kinds = (report) => Array.from(strengthAnalysisCards(report), (card) => (card.dataset?.hardSets ? "hard-sets" : card.title));
  const planOnly = { hard_sets: { mapping: MAPPING, weeks: [week("2026-11-30", {}, { legs: 6 })] }, weeks: [{ week_start: "2026-11-30", sessions: 0, upper: 0, legs: 0, unknown: 0 }] };
  assert.deepEqual(kinds(planOnly), ["hard-sets"]);
  assert.deepEqual(kinds({ ...planOnly, weeks: [{ ...planOnly.weeks[0], sessions: 1, legs: 1 }] }), ["hard-sets", "Oberkörper", "Beine"]);
  assert.deepEqual(kinds({ hard_sets: { weeks: [] }, weeks: planOnly.weeks }), [], "nothing without sessions and without a plan");
});

test("a region without a plan shows its number only", () => {
  const { hardSetsCard } = load();
  const card = hardSetsCard({ mapping: MAPPING, weeks: [week("2026-11-30", { pull: 3 })] });
  const [, , pull] = all(card, (node) => node.dataset?.region);
  assert.equal(pull.children[1].textContent, "3");
  assert.equal(all(pull, (node) => node.tag === "progress").length, 0);
});

test("the mapping table opens on request and lists category, region, warm-up and unmapped names", () => {
  const { hardSetsCard } = load();
  const details = all(hardSetsCard(SETS), (node) => node.tag === "details")[0];
  assert.equal(details.open, undefined, "collapsed");
  assert.equal(details.children[0].textContent, "Zuordnung");
  assert.ok(hasClass(details.children[1], "analysis-chart-table"));
  const rows = all(details, (node) => node.tag === "tr").map((row) => row.children.map((cell) => cell.textContent));
  assert.deepEqual(rows[0], ["Garmin-Kategorie", "Region"]);
  assert.deepEqual(rows.slice(1), [
    ["Kniebeuge", "Beine"], ["Kreuzheben", "Beine"], ["Bankdrücken", "Drücken"], ["Rudern", "Ziehen"], ["Unterarmstütz", "Rumpf"],
    ["Aufwärmen", "nicht gezählt"], ["Tragen", "Sonstige"],
  ]);
});

test("the derived value is labelled in the heading's info, not in a visible helper text", () => {
  const { hardSetsCard } = load();
  const card = hardSetsCard(SETS);
  const tip = all(card, (node) => hasClass(node, "analysis-info-tooltip"))[0];
  assert.match(tip.textContent, /Abgeleiteter Wert, nicht gemessen/);
  assert.equal(all(card, (node) => node.tag === "p").length, 0);
});

test("nothing shows without sets and without a plan", () => {
  const { hardSetsCard } = load();
  assert.equal(hardSetsCard(undefined), null);
  assert.equal(hardSetsCard({ weeks: [] }), null);
  assert.equal(hardSetsCard({ mapping: MAPPING, weeks: [week("2026-11-23"), week("2026-11-30", { other: 0 }, { other: 4 })] }), null, "a plan for Sonstige alone is not shown");
  assert.notEqual(hardSetsCard({ mapping: MAPPING, weeks: [week("2026-11-30", {}, { legs: 6 })] }), null, "a plan without sets shows");
  // Older weeks beyond the last four do not count as data of the current view.
  const old = [week("2026-10-05", { legs: 5 }), ...[2, 3, 4, 5].map((n) => week(`2026-11-0${n}`))];
  assert.equal(hardSetsCard({ mapping: MAPPING, weeks: old }), null);
});
