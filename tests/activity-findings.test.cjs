const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, fakeDocument, textOf } = require("./frontend-harness.cjs");

// #4606: the session report's findings in the session details, built from the report the MCP tool returns.
const { findings } = extractFunctions("activity-analysis.js", [
  "finite", "numberText", "clock", "REPORT_LABELS", "REPORT_BASIS", "REPORT_VERDICTS", "REPORT_PERCENT_THRESHOLDS", "reportInfoId",
  "REPORT_UNITS", "reportThresholdUnit", "reportNumber", "reportValue", "reportThreshold", "reportRow", "reportFact", "findings",
], { document: fakeDocument(), bindAnalysisPopover: () => {} });

const check = (id, verdict, extra = {}) => ({ id, title: id, value: null, unit: null, verdict, basis: "fixed", severity: 0, ...extra });
const report = {
  checks: [
    check("decoupling", "notable", { value: { decoupling_pct: 7.8 }, unit: "%", threshold: 5, rule: "Zweite gegen erste Hälfte", basis: "personal", severity: 38 }),
    check("heart_rate_cap", "ok", { value: { cap_bpm: 150, time_above_cap_pct: 4 }, unit: "%", threshold: 10, basis: "plan" }),
    check("steadiness", "ok", { value: 1.02, unit: null, threshold: 1.05, rule: "VI" }),
    check("wind", "unknown", { reason: "Kein Gegenwindwert (kein eigener Track)." }),
    check("rep_fade", "not_applicable", { reason: "ERG: der Trainer hielt die Leistung." }),
  ],
  notable: ["decoupling"],
  facts: [
    { id: "energy_before", value: { mean_balance_kcal: -120, reason: null } },
    { id: "plan_segments", value: { segments: [] } },
  ],
};
const rows = (section) => section.querySelectorAll(".activity-adherence-steps")[0].descendants().filter((node) => node.dataset.check);

test("a notable check leads with its value, threshold and basis, ok checks fold, unknown ones give their reason", () => {
  const section = findings(report);
  const text = textOf(section);
  assert.match(text, /Aerobe Entkopplung · 7,8 % · Regel ≤ 5 %\s*persönlich/);
  assert.match(text, /2 Prüfungen ok/);
  assert.match(text, /Herzfrequenz-Deckel · 4 % · Regel ≤ 10 %\s*Plan/);
  assert.match(text, /Wind \(geschätzt\) · Kein Gegenwindwert \(kein eigener Track\)\./);
  assert.match(text, /unbekannt/);
  assert.match(text, /entfällt/);
  assert.deepEqual(rows(section).map((row) => row.dataset.check), ["decoupling"]);
  // The ok rows sit inside the folded details, after the notable ones.
  const folded = section.children.find((child) => child.tag === "details");
  assert.ok(folded);
  assert.match(textOf(folded), /Gleichmäßigkeit · 1,02 fest/);
});

test("a count, seconds or temperature check shows the measure its rule judges, in its unit", () => {
  const text = textOf(findings({
    checks: [
      check("rep_target", "notable", { value: { reps: 6, missed_reps: 2 }, unit: "count", measure: 2, threshold: 1, severity: 40 }),
      check("heat", "ok", { value: 29, unit: "C", measure: 29, threshold: 32 }),
    ],
    notable: ["rep_target"],
  }));
  assert.match(text, /· 2 · Regel ≤ 1(?!\d)/);
  assert.match(text, /· 29 °C · Regel ≤ 32 °C/);
});

test("facts show as rows only when they have a plain text, and the section is absent without a report", () => {
  assert.match(textOf(findings(report)), /Energie vorherØ −120 kcal Bilanz/);
  assert.doesNotMatch(textOf(findings(report)), /Abschnitte gegen Plan/);
  assert.equal(findings(undefined), null);
  assert.equal(findings({ checks: [], notable: [], facts: [] }), null);
  // A single ok check says "Prüfung" in the singular.
  assert.match(textOf(findings({ checks: [check("hills", "ok")], notable: [] })), /1 Prüfung ok/);
});
