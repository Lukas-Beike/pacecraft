const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { extractFunctions } = require("./frontend-harness.cjs");

function nodes() {
  return {
    firstThresholdStoredLabel: { textContent: "LT1 Herzfrequenz (bpm)" },
    firstThresholdPercent: { textContent: "" },
  };
}

function render(profile) {
  const elements = nodes();
  const context = extractFunctions("views.js", ["renderFirstThresholdStored", "firstThresholdPercentText"], {
    document: { getElementById: (id) => elements[id] },
    state: { data: { performance: { metrics: { run_threshold_hr_bpm: { value: 170 } } } } },
  });
  context.renderFirstThresholdStored(profile);
  return elements;
}

test("a stored adopted estimate is marked on the stored bpm, the percent is display only (#3915)", () => {
  const adopted = render({ first_threshold_hr: "153", first_threshold_origin: "estimated" });
  assert.equal(adopted.firstThresholdStoredLabel.textContent, "LT1 Herzfrequenz (bpm, DFA-α1)");
  // 153 of today's 170 bpm threshold HR.
  assert.equal(adopted.firstThresholdPercent.textContent, "90 % LSHF");
  const measured = render({ first_threshold_hr: "144", first_threshold_origin: "measured" });
  assert.equal(measured.firstThresholdStoredLabel.textContent, "LT1 Herzfrequenz (bpm)");
  assert.equal(measured.firstThresholdPercent.textContent, "84,7 % LSHF");
  assert.equal(render({}).firstThresholdPercent.textContent, "");
});

test("the plan card names the method of an estimated cap source", () => {
  const plan = fs.readFileSync(path.join(__dirname, "../public/plan-views.js"), "utf8");
  assert.match(plan, /estimated: "DFA-α1"/);
});

function adoptContext({ dirty, other = "Ada" }) {
  // #4524: the run LT1 sits in the Schwellen editor; an unsaved LT1 edit gives way to the adopted value.
  const lt1Input = { value: "148" };
  const elements = { ...nodes(), profileForm: { elements: {} }, '#firstThresholdEditor [data-threshold-field="lt1_hr"]': lt1Input };
  const rendered = [];
  const dirtyFlags = [];
  const context = extractFunctions("settings.js", ["applyAdoptedFirstThreshold"], {
    $: (selector) => elements[selector.startsWith("#firstThresholdEditor") ? selector : selector.slice(1)],
    state: {
      profileDirty: dirty,
      profileBaseline: { name: "" },
      data: { profile: { first_threshold_hr: "145", name: "" }, first_threshold_estimate: null },
    },
    thresholdEdits: { run: { lt1_hr: "148" }, ride: {} },
    zoneSport: "run",
    thresholdChanges: () => null,
    profileFieldText: (value) => (typeof value === "string" ? value : ""),
    profileFormValues: () => ({ name: other }),
    determineChangedProfileFields: (values, baseline) => Object.fromEntries(Object.entries(values).filter(([key, value]) => value !== baseline[key])),
    renderFirstThresholdStored: (profile) => rendered.push(profile.first_threshold_hr),
    setDirtyIndicator: (id, flag) => dirtyFlags.push([id, flag]),
  });
  return { context, lt1Input, rendered, dirtyFlags };
}

test("an adopted estimate reaches the input and its label while the form holds other edits", () => {
  const { context, lt1Input, rendered, dirtyFlags } = adoptContext({ dirty: true });
  const estimate = { percent_lthr: 90, sessions: 4, quality: "low" };
  context.applyAdoptedFirstThreshold({ profile: { first_threshold_hr: "153", first_threshold_origin: "estimated", name: "" }, first_threshold_estimate: estimate });
  assert.equal(lt1Input.value, "153");
  assert.deepEqual(context.thresholdEdits.run, {});
  assert.equal(context.state.data.profile.first_threshold_origin, "estimated");
  assert.deepEqual(rendered, ["153"]);
  // The unsaved name edit stays, so the form is still dirty.
  assert.equal(context.state.profileDirty, true);
  assert.deepEqual(dirtyFlags, [["profileDirtyIndicator", true]]);
});

test("the form is clean again when the adopted value was its only edit", () => {
  const { context, dirtyFlags } = adoptContext({ dirty: true, other: "" });
  context.applyAdoptedFirstThreshold({ profile: { first_threshold_hr: "153", first_threshold_origin: "estimated" }, first_threshold_estimate: null });
  assert.equal(context.state.profileDirty, false);
  assert.deepEqual(dirtyFlags, [["profileDirtyIndicator", false]]);
});

test("a step test's LT1 is adopted with the same refresh as the profile's estimate (#3833)", async () => {
  const calls = [];
  const receipt = { changes: [{ id: "c1" }], text: "LT1 153 bpm · Deckel 151 → 153 bpm", hints: [], previews: [] };
  const result = { adopted: true, profile: { first_threshold_hr: "153" }, first_threshold_estimate: null, threshold_receipt: receipt };
  const context = extractFunctions("plan-views.js", ["adoptStepTestValue"], {
    state: { data: { profile: {} } },
    api: async (url, options) => { calls.push(["api", url, JSON.parse(options.body)]); return result; },
    applyAdoptedFirstThreshold: (value) => calls.push(["apply", value]),
    invalidateContextPreview: () => calls.push(["invalidate"]),
    showZoneReceipt: (...args) => calls.push(["receipt", ...args]),
    toast: (text) => calls.push(["toast", text]),
    load: async () => { calls.push(["load"]); },
    requestConfirmation: async () => true,
  });
  await context.adoptStepTestValue("act_1", { key: "lt1", adopt: { heart_rate_bpm: 152 } }, { disabled: false });
  assert.deepEqual(calls.map(([name]) => name), ["api", "apply", "invalidate", "receipt", "toast", "load"]);
  assert.deepEqual(calls[0][2], { step_test: "act_1", heart_rate_bpm: 152 });
  assert.equal(calls[1][1], result);
  // The receipt keeps its undo although it is out of view here (#4518).
  assert.deepEqual(calls[3].slice(1), ["Stufentest: LT1 153 bpm · Deckel 151 → 153 bpm", receipt.changes, receipt]);
});

function adoptSettingsContext(result, { inZoneSettings }) {
  const calls = [];
  const context = extractFunctions("settings.js", ["adoptFirstThresholdPercent", "adoptLt2Value", "mergedLt2Receipt"], {
    state: { data: { profile: {} } },
    api: async (url, options) => { calls.push(["api", url, JSON.parse(options.body)]); return result; },
    loadThresholdEstimates: async () => { calls.push(["estimates"]); },
    applyAdoptedFirstThreshold: () => {},
    invalidateContextPreview: () => {},
    showZoneReceipt: (...args) => calls.push(["receipt", ...args]),
    toast: (text) => calls.push(["toast", text]),
    load: async () => {},
    loadZones: async () => { calls.push(["zones"]); },
    reloadZonesAndThresholds: async () => { calls.push(["reload"]); },
  });
  const button = { disabled: false, closest: (selector) => (inZoneSettings && selector === "#zoneSettings" ? {} : null) };
  return { calls, context, button };
}

test("an adopted LT1 shows the threshold receipt with its undo, prefixed by the method (#4518)", async () => {
  const receipt = { changes: [{ id: "c1" }], text: "LT1 153 bpm", hints: ["LT1 bleibt 153 bpm, jetzt 90 % der LT2 – prüfen?"], previews: [] };
  const inView = adoptSettingsContext({ adopted: true, threshold_receipt: receipt }, { inZoneSettings: true });
  await inView.context.adoptFirstThresholdPercent(90, inView.button);
  assert.deepEqual(inView.calls.map(([name]) => name), ["api", "receipt", "zones"]);
  assert.deepEqual(inView.calls[1].slice(1), ["DFA-α1: LT1 153 bpm", receipt.changes, receipt]);
  // In Analyse the receipt is out of view: the toast says it.
  const outside = adoptSettingsContext({ adopted: true, threshold_receipt: receipt }, { inZoneSettings: false });
  await outside.context.adoptFirstThresholdPercent(90, outside.button);
  assert.deepEqual(outside.calls.map(([name]) => name), ["api", "receipt", "toast", "zones"]);
  // Already stored: no receipt, the toast only.
  const stored = adoptSettingsContext({ adopted: false }, { inZoneSettings: true });
  await stored.context.adoptFirstThresholdPercent(90, stored.button);
  assert.deepEqual(stored.calls.map(([name]) => name), ["api", "toast"]);
  assert.equal(stored.calls[1][1], "Wert aus DFA-α1 ist bereits übernommen");
});

test("an estimate row names its window in the adoption request (#4518)", async () => {
  const lt1 = adoptSettingsContext({ adopted: false }, { inZoneSettings: true });
  await lt1.context.adoptFirstThresholdPercent(90, lt1.button, 12);
  assert.deepEqual(JSON.parse(JSON.stringify(lt1.calls[0][2])), { percent_lthr: 90, window_weeks: 12 });
  // The offers send no window: the 60 days of the profile read.
  const offer = adoptSettingsContext({ adopted: false }, { inZoneSettings: true });
  await offer.context.adoptFirstThresholdPercent(90, offer.button);
  assert.deepEqual(JSON.parse(JSON.stringify(offer.calls[0][2])), { percent_lthr: 90 });
  const lt2 = adoptSettingsContext({ threshold_receipt: { changes: [], text: "", hints: [], previews: [] } }, { inZoneSettings: true });
  await lt2.context.adoptLt2Value("run", { source: "step_test", name: "Stufentest", activity_id: "act_1", window_weeks: 6 }, { value: "pace", shown: 256, label: "Pace" }, {});
  assert.deepEqual(JSON.parse(JSON.stringify(lt2.calls[0][2])), { sport: "run", source: "step_test", value: "pace", shown: 256, activity_id: "act_1", window_weeks: 6 });
});

test("an adopted LT2 shows the threshold receipt named by its source (#4518)", async () => {
  const receipt = { changes: [{ id: "c1" }], text: "LT2 172 bpm · HF-Zonen angepasst · Deckel 151 → 153 bpm", hints: [], previews: [] };
  const row = { source: "dfa_alpha1", name: "DFA-α1" };
  const item = { value: "heart_rate", shown: 172, label: "Herzfrequenz" };
  const adopted = adoptSettingsContext({ threshold_receipt: receipt }, { inZoneSettings: true });
  assert.equal(await adopted.context.adoptLt2Value("run", row, item, {}), true);
  assert.deepEqual(adopted.calls.map(([name]) => name), ["api", "receipt", "reload"]);
  // The receipt is built in the page's realm: compare it as data.
  assert.deepEqual(JSON.parse(JSON.stringify(adopted.calls[1].slice(1))), ["DFA-α1: LT2 172 bpm · HF-Zonen angepasst · Deckel 151 → 153 bpm", receipt.changes, receipt]);
  // The value already in effect changes nothing: no receipt, a toast.
  const same = adoptSettingsContext({ threshold_receipt: { changes: [], text: "", hints: [], previews: [] } }, { inZoneSettings: true });
  await same.context.adoptLt2Value("run", row, item, {});
  assert.deepEqual(same.calls.map(([name]) => name), ["api", "toast", "reload"]);
  assert.equal(same.calls[1][1], "DFA-α1: Herzfrequenz bereits übernommen");
  // Pulse, then pace of the same row: one receipt keeps both, with one undo.
  const both = adoptSettingsContext({ threshold_receipt: receipt }, { inZoneSettings: true });
  const shown = { texts: [], changes: [], hints: [], previews: [] };
  await both.context.adoptLt2Value("run", row, item, {}, shown);
  await both.context.adoptLt2Value("run", row, { value: "pace", shown: 256, label: "Pace" }, {}, shown);
  const last = both.calls.filter(([name]) => name === "receipt").at(-1);
  assert.equal(last[1], `DFA-α1: ${receipt.text} · ${receipt.text}`);
  assert.deepEqual(last[2], [{ id: "c1" }, { id: "c1" }]);
});
