const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, fakeDocument, textOf } = require("./frontend-harness.cjs");

// #4646: the "Plananpassung" card of an illness pause sends it to Intervals.icu only with the athlete's switch.
const NAMES = ["replanApplyBody", "replanSyncNote", "applyReplan", "plannedReplanCard", "replanReceiptLine", "replanRow", "replanMinutes", "REPLAN_TRIGGER_LABELS", "MOVE_DAY_FORMAT", "replanCheckButton", "replanDismissed", "dismissedReplanId", "replanReceipt", "replanChecked", "REPLAN_UNDO_KEY"];

function loadCard(latestReplan, answer, { intervals = true } = {}) {
  const requests = [];
  const undos = [];
  const state = { data: { planning: { latest_replan: latestReplan }, configured: { intervals } } };
  const context = extractFunctions("plan-views.js", NAMES, {
    document: fakeDocument(),
    state,
    $: () => ({}),
    providerIds: () => ({ intervals: "intervals" }),
    api: async (path, options) => { requests.push({ path, body: JSON.parse(options.body), timeoutMs: options.timeoutMs }); return answer; },
    dateLabel: (value) => `d:${value}`,
    dateFromKey: (value) => new Date(`${value}T12:00:00Z`),
    announcePlanChange() {},
    appendPlanNotes() {},
    batchUndoButton: (_changes, _status, undone) => { undos.push(undone); return ""; },
    renderPlanned() {},
    localStorage: { getItem: () => "", setItem() {} },
  });
  return { context, requests, undos };
}

const changes = [{ date: "2026-12-07", name: "Lauf", blocking_triggers: ["illness"], before: { duration_minutes: 55 }, after: { duration_minutes: 0 } }];
const illness = { id: "p1", status: "preview", changes, illness_pause: { approved: false, start_date: "2026-12-07", end_date: "2026-12-09" } };
const switchOf = (card) => card.descendants().find((node) => node.tag === "input" && node.type === "checkbox");
const buttonOf = (card, label) => card.descendants().find((node) => node.tag === "button" && textOf(node) === label);

test("the switch is part of an illness pause card only, off by default", () => {
  const { context } = loadCard(illness, {});
  const card = context.plannedReplanCard();
  const send = switchOf(card);
  assert.equal(send.checked, undefined);
  assert.equal(textOf(card).includes("Auch an Intervals.icu senden"), true);
  const plain = loadCard({ ...illness, illness_pause: null }, {}).context.plannedReplanCard();
  assert.equal(textOf(plain).includes("Intervals.icu"), false);
  assert.equal(switchOf(plain), undefined);
  // An already approved pause needs no sync of its own.
  const approved = loadCard({ ...illness, illness_pause: { ...illness.illness_pause, approved: true } }, {}).context.plannedReplanCard();
  assert.equal(switchOf(approved), undefined);
  // Without an Intervals.icu key the send could only fail: no switch.
  assert.equal(switchOf(loadCard(illness, {}, { intervals: false }).context.plannedReplanCard()), undefined);
});

test("undoing a sent pause says the pause stays at Intervals.icu", async () => {
  const sent = { status: "ok", updated: 1, changes: [{ id: "c1" }], illness_pause: illness.illness_pause, intervals_sync: { status: "ok", synced: 3 } };
  for (const [sync, expected] of [[sent.intervals_sync, "Zurückgenommen. Die Krankheitspause bleibt in Intervals.icu."], [undefined, "Zurückgenommen."]]) {
    const { context, undos } = loadCard(illness, { ...sent, intervals_sync: sync });
    const card = context.plannedReplanCard();
    if (sync) switchOf(card).checked = true;
    buttonOf(card, "Übernehmen").fire("click");
    await new Promise((resolve) => setImmediate(resolve));
    context.plannedReplanCard();
    undos.at(-1)();
    assert.equal(textOf(context.plannedReplanCard()), expected);
  }
});

test("Übernehmen sends the Intervals.icu field only with the switch on", () => {
  for (const [on, expected] of [[false, { adjustment_id: "p1", confirmed: true }], [true, { adjustment_id: "p1", confirmed: true, sync_illness_to_intervals: true }]]) {
    const { context, requests } = loadCard(illness, { status: "ok", updated: 1, changes: [] });
    const card = context.plannedReplanCard();
    switchOf(card).checked = on;
    buttonOf(card, "Übernehmen").fire("click");
    // The send runs inside the request, so it gets the server's provider time.
    assert.deepEqual(requests, [{ path: "/api/planning/replan/apply", body: expected, timeoutMs: on ? 55_000 : undefined }]);
  }
});

test("the receipt names the paused days sent, or that the send failed while the apply stands", async () => {
  const sent = { status: "ok", updated: 2, changes: [], illness_pause: illness.illness_pause, intervals_sync: { status: "ok", synced: 3 } };
  const { context } = loadCard(illness, sent);
  const card = context.plannedReplanCard();
  switchOf(card).checked = true;
  buttonOf(card, "Übernehmen").fire("click");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(textOf(context.plannedReplanCard()), "Angepasst: 2 Einheiten · Krankheitspause an Intervals.icu gesendet: 3 Tage (d:2026-12-07–d:2026-12-09)");
  assert.equal(context.replanSyncNote({ intervals_sync: { status: "error", error: "x" } }), " · Senden an Intervals.icu fehlgeschlagen");
  assert.equal(context.replanSyncNote({ intervals_sync: null }), "");
  assert.equal(context.replanSyncNote({}), "");
});
