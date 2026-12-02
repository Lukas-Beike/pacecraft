const { test, expect, todayIn } = require("./helpers/today");
const { showCalendarDay } = require("./helpers/ui");

// Routes miss requests that pass through the service worker's fetch listener (#3842).
test.use({ serviceWorkers: "block" });

test("@responsive a coming week shows what the plan checks find in it, without the Coach (#4404 G5)", async ({ page, request }) => {
  test.setTimeout(120_000);
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  let unitDate = "";
  // The first planned unit after tomorrow carries the finding, so its week has a plan.
  await page.route(/\/api\/(bootstrap|plan)(\?|$)/, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    if (!unitDate) {
      const after = todayIn("UTC");
      const dates = (body.planned || []).filter((unit) => unit.local_id && !unit.is_completed_activity).map((unit) => String(unit.date || "").slice(0, 10)).filter((day) => day > after).sort();
      unitDate = dates[1] || dates[0] || "";
    }
    await route.fulfill({ response, json: body });
  });
  await page.route("**/api/plan/checks", async (route) => {
    await route.fulfill({ json: { findings: [{ code: "run_spike", blocking: false, dates: [unitDate], message: "x", evidence_strength: "x", evidence: { severity: "warning" } }, { code: "complaint_recurring", blocking: false, dates: [], message: "x", evidence_strength: "x", evidence: {} }] } });
  });
  await page.goto("/#plan/overview");
  await page.waitForFunction(() => state.initialStateLoaded);
  expect(unitDate).not.toBe("");
  await showCalendarDay(page, unitDate);
  const card = page.locator(".plan-check");
  await expect(card).toBeVisible();
  await expect(card.getByRole("heading", { name: "Plan-Prüfung" })).toBeVisible();
  const note = card.locator(".message-plan-note").filter({ hasText: "Laufsprung" });
  await expect(note).toContainText("Warnung: Laufsprung am");
  await expect(note).toHaveClass(/is-warning/);
  // A finding without days belongs to the running week, with or without a plan there (Gitar #4498).
  await showCalendarDay(page, todayIn("UTC"));
  await expect(page.locator(".plan-check .message-plan-note").filter({ hasText: "Hinweis: Wiederkehrende Beschwerden" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
