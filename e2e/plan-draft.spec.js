const { test, expect } = require("@playwright/test");

// The specs mock the draft routes: a draft is staged over MCP, which the fixture runtime has no client for (#4645).
test.use({ serviceWorkers: "block" });

const DRAFT = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Halbmarathon Aufbau",
  goal: "Halbmarathon",
  start_date: "2099-01-05",
  end_date: "2099-02-01",
  unit_count: 12,
  stale: false,
  created_at: "2098-12-30T08:00:00+00:00",
  plan_check_notes: [{ code: "run_spike", blocking: false, dates: ["2099-01-22"], message: "Laufsprung", evidence_strength: "medium", evidence: {} }],
};

// The list shows the draft until a write closed it; each write is recorded.
async function mockDrafts(page, { writes, failApprove = null }) {
  let open = true;
  await page.route(/\/api\/training-plans\/drafts(\/.*)?$/, async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() === "GET") return route.fulfill({ json: { drafts: open ? [DRAFT] : [] } });
    writes.push([path, request.postDataJSON()]);
    if (path.endsWith("/approve") && failApprove) return route.fulfill({ status: 409, json: failApprove });
    open = false;
    if (path.endsWith("/discard")) return route.fulfill({ json: { ok: true, status: "discarded", artifact_id: DRAFT.id } });
    return route.fulfill({ json: { ok: true, status: "committed", artifact_id: DRAFT.id, plan_id: "", library_entry_ids: [], plan_check_notes: DRAFT.plan_check_notes, changes: [] } });
  });
}

async function openPlans(page, request) {
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  await page.goto("/#plan/plans");
  await page.waitForFunction(() => state.initialStateLoaded);
}

test("@responsive the Pläne tab shows a staged draft and approves it", async ({ page, request }) => {
  test.setTimeout(180_000);
  const writes = [];
  await mockDrafts(page, { writes });
  await openPlans(page, request);
  const card = page.locator("#plans .library-card[data-plan-status='draft']");
  await expect(card.locator("h4")).toHaveText("Halbmarathon Aufbau");
  await expect(card.locator("div > span").first()).toHaveText("Entwurf");
  await expect(card).toContainText("12 Einheiten");
  await expect(card.locator(".plan-check h5")).toHaveText("Plan-Prüfung");
  await expect(card.locator(".plan-check .message-plan-note")).toContainText("Laufsprung");
  await expect(card.getByRole("button")).toHaveText(["Übernehmen", "Verwerfen"]);
  await expect(card.getByRole("button", { name: "Übernehmen" })).toHaveClass(/push-button/);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();

  await card.getByRole("button", { name: "Übernehmen" }).click();
  await expect(card).toHaveCount(0);
  expect(writes).toEqual([[`/api/training-plans/drafts/${DRAFT.id}/approve`, {}]]);
});

test("@responsive Verwerfen closes the draft without a plan", async ({ page, request }) => {
  test.setTimeout(180_000);
  const writes = [];
  await mockDrafts(page, { writes });
  await openPlans(page, request);
  const card = page.locator("#plans .library-card[data-plan-status='draft']");
  await card.getByRole("button", { name: "Verwerfen" }).click();
  await expect(card).toHaveCount(0);
  expect(writes).toEqual([[`/api/training-plans/drafts/${DRAFT.id}/discard`, {}]]);
});

test("@responsive a draft on an older plan stays and says why", async ({ page, request }) => {
  test.setTimeout(180_000);
  const writes = [];
  await mockDrafts(page, { writes, failApprove: { error: "Der lokale Plan wurde inzwischen geändert.", reason: "planning_revision_conflict" } });
  await openPlans(page, request);
  const card = page.locator("#plans .library-card[data-plan-status='draft']");
  await card.getByRole("button", { name: "Übernehmen" }).click();
  await expect(card.locator(".planned-move-status")).toHaveText("Der lokale Plan wurde inzwischen geändert.");
  await expect(card.getByRole("button", { name: "Übernehmen" })).toBeEnabled();
  await expect(card.getByRole("button", { name: "Verwerfen" })).toBeEnabled();
});
