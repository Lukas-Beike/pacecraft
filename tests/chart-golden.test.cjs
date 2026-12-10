const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const { extractFunctions, loadPublicScript, FakeElement, fakeDocument } = require("./frontend-harness.cjs");

// Golden renders of the chart view (the shared chart of the body history): fixed synthetic data
// in, the produced element tree serialized to text, compared to the committed fixture.
const FIXTURES = path.join(__dirname, "fixtures", "chart-golden");

function chartDocument() {
  const document = fakeDocument();
  document.getElementById = () => new FakeElement();
  document.body = new FakeElement("body");
  return document;
}

// One line per node: tag (svg: for the SVG namespace), attributes and explicitly set properties with their exact
// names (an explicit "" or false stays visible), data-*, style, listener types with counts, then the children indented.
const INTERNAL = new Set(["tag", "tagName", "children", "attributes", "dataset", "style", "listeners", "classList", "className", "focused", "namespace", "textContent"]);
const SVG_NS = "http://www.w3.org/2000/svg";
function serialize(node, depth = 0) {
  const pad = "  ".repeat(depth);
  if (typeof node === "string") return `${pad}"${node}"`;
  const attributes = {};
  if (node.className) attributes.class = node.className;
  for (const key of node._explicit) {
    if (!INTERNAL.has(key) && node[key] !== undefined) attributes[key] = String(node[key]);
  }
  Object.assign(attributes, node.attributes);
  for (const [key, value] of Object.entries(node.style)) attributes[`style.${key}`] = String(value);
  for (const [key, value] of Object.entries(node.dataset)) attributes[`data-${key.replaceAll(/[A-Z]/g, (letter) => `-${letter.toLowerCase()}`)}`] = String(value);
  for (const [type, count] of Object.entries(node._listenerCounts)) attributes[`on:${type}`] = String(count);
  const rendered = Object.keys(attributes).sort().map((key) => ` ${key}="${attributes[key]}"`).join("");
  const prefix = node.namespace === SVG_NS ? "svg:" : "";
  return [`${pad}<${prefix}${node.tag}${rendered}>`, ...node.children.map((child) => serialize(child, depth + 1))].join("\n");
}

function expectGolden(name, node) {
  const file = path.join(FIXTURES, `${name}.txt`);
  const actual = `${serialize(node)}\n`;
  if (process.env.UPDATE_CHART_GOLDEN) { fs.mkdirSync(FIXTURES, { recursive: true }); fs.writeFileSync(file, actual, "utf8"); }
  assert.equal(actual, fs.readFileSync(file, "utf8").replaceAll("\r\n", "\n"));
}

// One sandbox for the real scripts; the browser globals they read are stubbed with fixed values.
function chartContext(innerWidth) {
  const document = chartDocument();
  const AppFormat = require("../public/format.js");
  const context = vm.createContext({ document, AppFormat, innerWidth, innerHeight: 800, state: { data: { profile: { timezone: "Europe/Berlin" }, configured: {} } }, history: { state: {}, replaceState() {}, pushState() {} }, location: { href: "" }, addEventListener() {}, api: async () => ({}), AppViewRefresh: { create: () => () => {} }, matchMedia: () => ({ matches: false, addEventListener() {} }) });
  extractFunctions("components.js", ["h", "SVG_NS", "svgNode", "table", "createStatusChip", "createLoadingState", "createErrorState", "DATA_LOAD_TIMEOUT_MS"], context);
  extractFunctions("shared.js", ["makeScrollRegionFocusable", "dateLabel", "formatDuration", "formatPace"], context);
  return context;
}

test("an analysis chart keeps its rendered tree: pace axis in s/km, a range band, a target line", () => {
  const context = chartContext(1200);
  const { addDateKey } = extractFunctions("views.js", ["dateFromKey", "localDateKey", "addDateKey"], context);
  loadPublicScript("body-charts.js", context);
  const pace = [{ label: "Schwellenpace", source: "Garmin Connect", color: 0, points: [
    { date: "2026-10-05", value: 300 }, { date: "2026-10-06", value: null }, { date: "2026-10-07", value: 295 }, { date: "2026-10-08", value: 290 },
  ] }, { label: "Zielpace", line: "dashed", points: [{ date: "2026-10-05", value: 310 }, { date: "2026-10-08", value: 305 }], range: { lower: 285, upper: 315, status: "provisional" } }];
  const sleep = [{ label: "Schlafdauer", unit: "h", bars: true, connected: true, average: true, target: 8, points: [
    { date: "2026-10-05", value: 7.5 }, { date: "2026-10-06", value: 6.8 }, { date: "2026-10-07", value: 8.2 },
  ] }];
  assert.equal(typeof addDateKey, "function");
  expectGolden("analysis-pace", context.analysisChart("Laufpace", pace, "s/km", "2026-10-05", "2026-10-08", "Pace aus Garmin."));
  expectGolden("analysis-target", context.analysisChart("Schlaf", sleep, "h", "2026-10-05", "2026-10-07", "Schlaf aus Garmin."));
  const narrow = chartContext(390);
  extractFunctions("views.js", ["dateFromKey", "localDateKey", "addDateKey"], narrow);
  loadPublicScript("body-charts.js", narrow);
  expectGolden("analysis-pace-narrow", narrow.analysisChart("Laufpace", pace, "s/km", "2026-10-05", "2026-10-08", "Pace aus Garmin."));
});

test("a wide development chart uses up to 800 px and its entries share one info icon at the heading (#4604)", () => {
  const read = (innerWidth, options) => {
    const context = chartContext(innerWidth);
    extractFunctions("views.js", ["dateFromKey", "localDateKey", "addDateKey"], context);
    loadPublicScript("body-charts.js", context);
    const first = { label: "FTP", color: 0, cadenceDays: 7, points: [{ date: "2026-10-05", value: 250 }, { date: "2026-10-19", value: 255 }] };
    const second = { label: "LT1", color: 1, cadenceDays: 7, points: [{ date: "2026-10-05", value: 220 }, { date: "2026-10-19", value: 225 }] };
    return serialize(context.analysisChart("Leistungsschwelle", [first, second], "W", "2026-10-05", "2026-10-19", "Hinweis.", { calendarWeeks: true, ...options }));
  };
  const wide = read(1440, { wide: true });
  assert.match(wide, /viewBox="0 0 800 200"/);
  assert.match(wide, /data-wide-plot="true"/);
  assert.match(wide, /class="analysis-chart-legend is-merged"/);
  assert.equal([...wide.matchAll(/aria-label="Leistungsschwelle: Informationen"/g)].length, 1);
  assert.doesNotMatch(wide, /Erklärung zu /, "the entries are plain labels");
  // Without the option, and below the desktop width, the chart is as before.
  assert.match(read(1440, {}), /viewBox="0 0 460 200"/);
  assert.match(read(1440, {}), /Erklärung zu FTP/);
  assert.match(read(900, { wide: true }), /viewBox="0 0 680 200"/);
});

test("a series without a drawn line leaves the legend and the axis; the table shows an empty cell without a date (#3928)", () => {
  const context = chartContext(1200);
  extractFunctions("views.js", ["dateFromKey", "localDateKey", "addDateKey"], context);
  loadPublicScript("body-charts.js", context);
  const drawn = { label: "Schwelle", color: 0, cadenceDays: 7, points: [{ date: "2026-10-05", value: 100 }, { date: "2026-10-19", value: 105 }] };
  // One reading only: nothing to draw, and an observed date that must not follow an empty cell.
  const single = { label: "LT1", color: 1, cadenceDays: 7, points: [{ date: "2026-10-05", value: null }, { date: "2026-10-12", value: 900, observedDate: "2026-10-12" }, { date: "2026-10-19", value: null, observedDate: "2026-09-06" }] };
  const text = serialize(context.analysisChart("Schwellen", [drawn, single], "W", "2026-10-05", "2026-10-19", "Hinweis.", { calendarWeeks: true }));
  assert.match(text, /"Schwelle"/);
  assert.doesNotMatch(text, /Erklärung zu LT1/, "no legend entry for a series with one reading");
  const ticks = [...text.matchAll(/class="analysis-value-tick"[^>]*>\n\s+"([^"]+)"/g)].map((match) => Number(match[1].replace(",", ".")));
  assert.ok(ticks.length > 1 && Math.max(...ticks) < 200, `the single reading sets no axis tick: ${ticks}`);
  assert.doesNotMatch(text, /"– · letzter Messwert/, "an empty cell names no date");
  assert.match(text, /Daten für 2 von 3 Wochen vorhanden/, "the week count is the chart's own, not the number of points");
});

test("data that starts late in the period names its start, and a pulse chart keeps a ten-beat range (#3928)", () => {
  const context = chartContext(1200);
  extractFunctions("views.js", ["dateFromKey", "localDateKey", "addDateKey"], context);
  loadPublicScript("body-charts.js", context);
  const late = { label: "Ruhepuls", color: 0, cadenceDays: 7, points: [{ date: "2026-11-02", value: 50 }, { date: "2026-11-09", value: 51 }, { date: "2026-11-16", value: 49 }] };
  const text = serialize(context.analysisChart("Ruhepuls", [late], "bpm", "2026-08-31", "2026-11-16", "Hinweis.", { calendarWeeks: true, showLegend: false }));
  assert.match(text, /"Daten ab 02\.11\.2026\."/);
  const ticks = [...text.matchAll(/class="analysis-value-tick"[^>]*>\n\s+"([^"]+)"/g)].map((match) => Number(match[1].replace(",", ".")));
  assert.ok(Math.max(...ticks) - Math.min(...ticks) >= 10, `the axis spans at least ten beats: ${ticks}`);
  // Data over the whole period names no start.
  const whole = { ...late, points: [{ date: "2026-08-31", value: 50 }, ...late.points] };
  assert.doesNotMatch(serialize(context.analysisChart("Ruhepuls", [whole], "bpm", "2026-08-31", "2026-11-16", "Hinweis.", { calendarWeeks: true, showLegend: false })), /Daten ab/);
});
