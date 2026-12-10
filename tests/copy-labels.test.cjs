const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, fakeDocument } = require("./frontend-harness.cjs");

test("a nutrition entry without a recorded basis is labelled by its source and leaves the sync state to the card", () => {
  const { nutritionBasisLabel } = extractFunctions("nutrition.js", ["nutritionBasisLabel"]);
  assert.equal(nutritionBasisLabel(undefined, "Manuelle Angabe"), "Manuelle Angabe");
  assert.equal(nutritionBasisLabel({ kind: "packaging_label" }, "Erfasst"), "Verpackungsangabe");
  assert.equal(nutritionBasisLabel({ kind: "composite" }, "Erfasst"), "");
});

test("release changes are grouped as Neu, Verbessert, Behoben and the rest, without type and pull request number", () => {
  const { releaseChangeGroups } = extractFunctions("views.js", ["releaseChangeGroups"]);
  const groups = releaseChangeGroups([
    "feat(calendar): sport filter for the week and month (#2853)",
    "fix: a restart closes the refreshes left running",
    "feat!: breaking change",
    "docs(spec): unlinking a race (#2860)",
    "Revert \"feat(x): something\"",
    "perf(analysis): keep the session curves across restarts (#2821) (#3035)",
    "perf: faster start",
    "perf(hooks): the guard scans long commands in linear time (#3129)",
  ]);
  assert.deepEqual(JSON.parse(JSON.stringify(groups)), {
    feat: ["calendar: sport filter for the week and month", "breaking change"],
    // A performance change to the app is noticeable; one to the tooling stays Technik.
    perf: ["analysis: keep the session curves across restarts (#2821)", "faster start"],
    fix: ["a restart closes the refreshes left running"],
    other: ["spec: unlinking a race", "Revert \"feat(x): something\"", "hooks: the guard scans long commands in linear time"],
  });
});

test("a change that rounds to zero carries no sign (#3933)", () => {
  const AppFormat = require("../public/format.js");
  const { analysisChange } = extractFunctions("body-charts.js", ["analysisChange"], {
    analysisValue: (value, unit) => `${AppFormat.number(value, { digits: 1, minDigits: 1 })} ${unit}`,
    formatPace: AppFormat.pace,
  });
  assert.equal(analysisChange(0.4, "kg"), "+0,4 kg");
  assert.equal(analysisChange(-0.4, "kg"), "−0,4 kg");
  assert.equal(analysisChange(0.04, "kg"), "0,0 kg");
  assert.equal(analysisChange(-4, "s/km"), "−0:04 /km");
  assert.equal(analysisChange(0.2, "s/km"), "0:00 /km");
});

// Weight and body fat name their change by the edge means, never last minus first (#4037).
test("the body charts name the change by the edge means", () => {
  const AppFormat = require("../public/format.js");
  const { analysisEdgeChangeText } = extractFunctions("body-charts.js", ["analysisEdgeChangeText", "analysisChange"], {
    analysisValue: (value, unit) => `${AppFormat.number(value, { digits: 1, minDigits: 1 })} ${unit}`,
    formatPace: AppFormat.pace,
  });
  assert.equal(analysisEdgeChangeText({ span_days: 7, first_mean: 73.83, last_mean: 72.43, change: -1.4 }, "kg"), "Änderung (Wochenmittel): −1,4 kg · Ø 73,8 kg → Ø 72,4 kg");
  assert.equal(analysisEdgeChangeText({ span_days: 14, first_mean: 20, last_mean: 20.04, change: 0.04 }, "%"), "Änderung (Mittel von 2 Wochen): 0,0 % · Ø 20,0 % → Ø 20,0 %");
  // An empty edge leaves a body series without a change line, not with last minus first (Gitar, #4191).
  const { analysisChangeText } = extractFunctions("body-charts.js", ["analysisChangeText", "analysisEdgeChangeText", "analysisChange"], {
    analysisValue: (value, unit) => `${AppFormat.number(value, { digits: 1, minDigits: 1 })} ${unit}`,
    formatPace: AppFormat.pace, dateLabel: (date) => date,
  });
  const readings = [{ date: "01.09.", value: 70 }, { date: "20.09.", value: 72 }];
  assert.equal(analysisChangeText({ edgeMeans: null }, readings[1], readings, "kg"), null);
  assert.equal(analysisChangeText({}, readings[1], readings, "kg"), "Seit 01.09.: +2,0 kg");
});

// The term list of docs/view-catalogue.md: one word per thing, none of the others in the client source (#3933).
test("the client source holds one word per thing", () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const dir = path.join(__dirname, "../public");
  const sources = fs.readdirSync(dir).filter((name) => /\.(js|html)$/.test(name)).map((name) => [name, fs.readFileSync(path.join(dir, name), "utf8")]);
  const other = ["Ruheherzfrequenz", "Ø Puls", "Pulszonen", "HF-Zone", "Ø Tempo", "Kadenz", "Power-Zonen", "Kurzzeitbelastung", "Langzeitbelastung", "Session-RPE-Last", "Athletenkontext", "Mit Coach lösen", "Mit Coach strukturieren", "Mit dem Coach", "Nicht gesetzt", "nicht konfiguriert", "Noch nicht getestet", "\"Krafttraining\"", ">Krafttraining<", "Trainingsbelastung", "Akute Belastung", "akute Belastung", "Training Effect", "Load-Focus", ">Thinking<", ": Thinking", ">Personal API<", "SDK-Login"];
  const found = sources.flatMap(([name, text]) => other.filter((word) => text.includes(word)).map((word) => `${name}: ${word}`));
  assert.deepEqual(found, []);
});

// A connection or freshness line shows a server timestamp in words, never as the ISO text (#3981).
test("connection and freshness lines never render a raw ISO timestamp", () => {
  const AppFormat = require("../public/format.js");
  const { formatTime } = extractFunctions("shared.js", ["formatTime"], { AppFormat, state: { data: {} } });
  const { freshnessMeta } = extractFunctions("sync-status.js", ["freshnessMeta"], { providerIds: () => ({ intervals: "intervals" }) });
  const iso = /\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/;
  for (const stamp of ["2026-11-21T10:00:00.123456+00:00", "2026-11-21 10:00:00.123456+00:00", "2026-11-21T10:00:00.123456", "not a time"]) {
    const line = freshnessMeta({ provider: "garmin", state: "ok", last_attempt_at: stamp, last_success_at: stamp, next_retry_at: stamp }, formatTime);
    assert.doesNotMatch(line, iso, stamp);
  }
  assert.equal(AppFormat.dateTime("2026-11-21 10:00:00.123456+00:00"), AppFormat.dateTime("2026-11-21T10:00:00.123+00:00"));
});
