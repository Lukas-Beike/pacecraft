const assert = require("node:assert/strict");
const { test } = require("node:test");
const vm = require("node:vm");
const { extractFunctions, fakeDocument, textOf } = require("./frontend-harness.cjs");

// The "Entwurf" card of the Pläne tab (#4645): a staged plan draft with its findings, "Übernehmen" and "Verwerfen".
const DRAFT = {
  id: "d1",
  name: "Halbmarathon Aufbau",
  start_date: "2026-12-14",
  end_date: "2027-01-10",
  unit_count: 12,
  plan_check_notes: [{ code: "run_spike" }],
};

function setup({ answers = [] } = {}) {
  const calls = [];
  const loads = [];
  const region = { textContent: "" };
  const document = fakeDocument();
  const context = extractFunctions(
    "plan-views.js",
    ["PLAN_STATUS_LABELS", "planReceipts", "announcePlanChange", "planDrafts", "loadPlanDrafts", "planDraftChecks", "planDraftCard"],
    {
      document,
      state: { sessionGeneration: 1, data: { plans: [] } },
      $: () => region,
      api: (path, options = {}) => {
        calls.push([path, options.body ? JSON.parse(options.body) : null]);
        const answer = answers.shift();
        return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer ?? { drafts: [DRAFT] });
      },
      load: () => { loads.push(true); return Promise.resolve(); },
      renderPlans: () => { calls.push(["render"]); },
      dateLabel: (day) => day.split("-").reverse().join("."),
      appendPlanNotes: (node, notes) => {
        for (const note of notes || []) {
          const span = document.createElement("span");
          span.textContent = `Hinweis: ${note.code}`;
          node.append(span);
        }
      },
    },
  );
  // The drafts are a script-level binding: reads and writes go through the context, not a copied property.
  const drafts = () => JSON.parse(vm.runInContext("JSON.stringify(planDrafts.list)", context));
  const open = (list) => {
    context.opened = list;
    vm.runInContext("planDrafts = { source: [], list: opened }", context);
  };
  return { context, calls, loads, region, drafts, open };
}

const buttons = (card) => card.descendants().filter((node) => node.tag === "button");

test("a draft shows as an Entwurf card with period, units, findings and the two buttons", () => {
  const { context } = setup();
  const card = context.planDraftCard(DRAFT, 0);

  assert.equal(card.dataset.planStatus, "draft");
  assert.ok(card.querySelector(".plan-check"));
  const text = textOf(card);
  for (const part of ["Halbmarathon Aufbau", "Entwurf", "14.12.2026 – 10.01.2027", "12 Einheiten", "Hinweis: run_spike"]) assert.ok(text.includes(part), part);
  assert.deepEqual(buttons(card).map((button) => [textOf(button), button.className]), [["Übernehmen", "push-button"], ["Verwerfen", "secondary-button"]]);
  assert.ok(!textOf(buttons(card)[0]).includes("Hinzufügen"));
});

test("a draft without findings or errors has no Plan-Prüfung, a refusal shows as a warning", () => {
  const { context } = setup();
  assert.ok(!textOf(context.planDraftCard({ ...DRAFT, plan_check_notes: [], unit_count: 1 }, 0)).includes("Plan-Prüfung"));
  assert.ok(textOf(context.planDraftCard({ ...DRAFT, plan_check_notes: [], unit_count: 1 }, 0)).includes("1 Einheit"));
  const refused = textOf(context.planDraftCard({ ...DRAFT, plan_check_notes: [], check_error: "Kalender belegt." }, 0));
  assert.ok(refused.includes("Plan-Prüfung") && refused.includes("Kalender belegt."));
});

test("Übernehmen sends the approval, keeps the receipt with its undo batch and reloads", async () => {
  const { context, calls, loads, region, drafts, open } = setup({ answers: [{ status: "committed", plan_id: "p1", changes: [{ id: "c1", after_hash: "h" }], plan_check_notes: [{ code: "run_spike" }] }] });
  open([DRAFT]);
  const card = context.planDraftCard(DRAFT, 0);

  await buttons(card)[0].fire("click");

  assert.deepEqual(calls, [["/api/training-plans/drafts/d1/approve", {}]]);
  assert.equal(loads.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(context.planReceipts.get("p1"))), { text: "Übernommen: Halbmarathon Aufbau", changes: [{ id: "c1", after_hash: "h" }], notes: [{ code: "run_spike" }] });
  assert.deepEqual(drafts(), []);
  assert.equal(region.textContent, "Übernommen: Halbmarathon Aufbau");
});

test("Verwerfen discards without a receipt", async () => {
  const { context, calls, region, open } = setup({ answers: [{ status: "discarded" }] });
  open([DRAFT]);

  await buttons(context.planDraftCard(DRAFT, 0))[1].fire("click");

  assert.deepEqual(calls, [["/api/training-plans/drafts/d1/discard", {}]]);
  assert.equal(context.planReceipts.size, 0);
  assert.equal(region.textContent, "Verworfen: Halbmarathon Aufbau");
});

test("a refusal stays on the card and an illness block asks for a second tap", async () => {
  const stale = Object.assign(new Error("Der lokale Plan wurde inzwischen geändert."), { reason: "planning_revision_conflict" });
  const illness = Object.assign(new Error("Krankheit gemeldet."), { reason: "illness_hard" });
  const { context, calls, loads } = setup({ answers: [stale, illness, { status: "committed", plan_id: "p1", changes: [] }] });
  const card = context.planDraftCard(DRAFT, 0);
  const [apply, discard] = buttons(card);

  await apply.fire("click");
  assert.equal(textOf(card.querySelector(".planned-move-status")), "Der lokale Plan wurde inzwischen geändert.");
  assert.equal(apply.disabled || discard.disabled, false);

  await apply.fire("click");
  assert.equal(textOf(card.querySelector(".planned-move-status")), "Krankheit gemeldet.");
  assert.equal(apply.textContent, "Trotzdem übernehmen");

  await apply.fire("click");
  assert.deepEqual(calls.map((call) => call[1]), [{}, {}, { accept_plan_findings: ["illness_hard"] }]);
  assert.equal(loads.length, 1);
});

test("the drafts are read once per loaded plan list", async () => {
  const { context, calls, drafts } = setup();
  const plans = context.state.data.plans;

  context.loadPlanDrafts();
  context.loadPlanDrafts();
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(calls, [["/api/training-plans/drafts", null], ["render"]]);
  assert.deepEqual(drafts(), [DRAFT]);
  context.state.data.plans = [...plans];
  context.loadPlanDrafts();
  assert.equal(calls.filter((call) => call[0] === "/api/training-plans/drafts").length, 2);
});
