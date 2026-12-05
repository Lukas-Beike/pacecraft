const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions } = require("./frontend-harness.cjs");

const context = extractFunctions(
  "analysis.js",
  ["paceAtHeartRateView", "PACE_AT_HEART_RATE_ENVIRONMENTS", "analysisSourceLabels", "analysisValidPoint"],
);
// The functions run in a vm realm; plain data compares by structure across it.
const plain = (value) => JSON.parse(JSON.stringify(value ?? null));
const paceAtHeartRateView = (trend) => plain(context.paceAtHeartRateView(trend));
const analysisSourceLabels = (texts) => plain(context.analysisSourceLabels(texts));

const outdoor = {
  status: "ok",
  heart_rate_band_bpm: [140, 149],
  sources: ["Garmin original speed/heart-rate streams"],
  sessions: [
    { date: "2026-11-09", activity_id: "act_2", pace_s_per_km: 336 },
    { date: "2026-10-12", activity_id: "act_1", pace_s_per_km: 340 },
    { date: "2026-09-21", activity_id: "act_0", pace_s_per_km: null },
  ],
};

test("the pace trend becomes one dated series per environment with a value (#4609)", () => {
  const view = paceAtHeartRateView({ run: { outdoor, indoor: { status: "insufficient_data" } } });
  assert.equal(view.series.length, 1);
  const [series] = view.series;
  assert.equal(series.label, "Pace bei 145 bpm");
  assert.equal(series.unit, "s/km");
  assert.equal(series.source, "Garmin");
  // Oldest first; a session without a pace stays out.
  assert.deepEqual(series.points, [{ date: "2026-10-12", value: 340 }, { date: "2026-11-09", value: 336 }]);
  assert.deepEqual([view.start, view.end], ["2026-10-12", "2026-11-09"]);
  assert.deepEqual(view.reasons, []);
});

test("two environments name themselves and span one period", () => {
  const indoor = { ...outdoor, heart_rate_band_bpm: [130, 139], sessions: [{ date: "2026-10-01", pace_s_per_km: 360 }, { date: "2026-11-20", pace_s_per_km: 352 }] };
  const view = paceAtHeartRateView({ run: { outdoor, indoor } });
  assert.deepEqual(view.series.map((item) => [item.label, item.color]), [["Outdoor · Pace bei 145 bpm", 0], ["Indoor · Pace bei 135 bpm", 1]]);
  assert.deepEqual([view.start, view.end], ["2026-10-01", "2026-11-20"]);
});

test("without a value there is no series and the reasons of the server are listed", () => {
  const view = paceAtHeartRateView({
    run: {
      outdoor: { status: "insufficient_data", not_covered: { code: "no_outdoor_run", label: "Kein Outdoor-Lauf im Zeitraum" } },
      indoor: { status: "insufficient_data", not_covered: { code: "no_indoor_run", label: "Kein Indoor-Lauf im Zeitraum" } },
    },
  });
  assert.deepEqual(view.series, []);
  assert.deepEqual(view.reasons, ["Kein Outdoor-Lauf im Zeitraum", "Kein Indoor-Lauf im Zeitraum"]);
  const window = paceAtHeartRateView({ status: "insufficient_data", not_covered: { code: "fewer_than_two_started_weeks", label: "Weniger als zwei begonnene Wochen" } });
  assert.deepEqual([window.series, window.reasons], [[], ["Weniger als zwei begonnene Wochen"]]);
  assert.deepEqual(paceAtHeartRateView(undefined).series, []);
});

test("source labels name the provider before original", () => {
  assert.deepEqual(analysisSourceLabels(["Garmin original speed/heart-rate streams"]), ["Garmin"]);
});
