const { test, expect, appToday, todayIn } = require("./helpers/today");
const { showCalendarDay } = require("./helpers/ui");

// Routes miss requests that pass through the service worker's fetch listener (#3842).
test.use({ serviceWorkers: "block" });

test("@responsive a coming week shows what the plan checks find in it, without the Coach (#4404 G5)", async ({ page, request }) => {
  test.setTimeout(120_000);
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  const today = await appToday(request);
  let unitDate = "";
  // The first planned unit after tomorrow carries the finding, so its week has a plan.
  await page.route(/\/api\/(bootstrap|plan)(\?|$)/, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    if (!unitDate) {
      const dates = (body.planned || []).filter((unit) => unit.local_id && !unit.is_completed_activity).map((unit) => String(unit.date || "").slice(0, 10)).filter((day) => day > today).sort();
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
  await showCalendarDay(page, today);
  await expect(page.locator(".plan-check .message-plan-note").filter({ hasText: "Wiederkehrende Beschwerden" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

// #4585: "Offen" tops the calendar overview with one link per open group; without an open item there is no card.
const open = (count, screen) => ({ status: "ok", count, samples: [], read: "x", screen });

test("@responsive the calendar overview opens with the Offen list and its links", async ({ page, request }) => {
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  await page.route("**/api/briefing", (route) => route.fulfill({ json: { as_of: todayIn("UTC"), open_kinds: [], items: {
    sessions_without_feedback: open(3, "#plan/overview"),
    session_analysis: { status: "not_covered", reason: "none" },
    missed_units: open(1, "#plan/overview"),
    moved_units: open(1, "#plan/overview"),
    stale_thresholds: open(1, "#more/profile"),
    infection_hint: { status: "unavailable" },
    incomplete_products: open(2, "#nutrition/products"),
    maintenance_due: open(1, "#more/equipment"),
  } } }));
  await page.goto("/#plan/overview");
  await page.waitForFunction(() => state.initialStateLoaded);
  const card = page.getByRole("region", { name: "Offen" });
  await expect(card).toBeVisible();
  // Only the session items stay here (#4834); the other kinds sit at the top of their own screens.
  await expect(card.getByRole("link")).toHaveText(["Einheiten ohne Feedback3›", "Verpasst oder verschoben2›"]);
  // The card sits above the calendar, and a row opens the screen that owns it.
  expect((await card.boundingBox()).y).toBeLessThan((await page.locator("#plannedCalendar").boundingBox()).y);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
  await page.evaluate(() => AppRouter.navigate("nutrition/products", { historyMode: "push" }));
  await expect(page.locator("#nutritionOffen").getByRole("link")).toHaveText(["Unvollständige Produkte2›"]);
  await page.evaluate(() => AppRouter.navigate("more/equipment", { historyMode: "push" }));
  await expect(page.locator("#equipmentOffen").getByRole("link")).toHaveText(["Wartung fällig1›"]);
  await page.evaluate(() => AppRouter.navigate("analysis/running", { historyMode: "push" }));
  await page.locator("#analysisOffen").getByRole("link", { name: /Schwellenwerte/ }).click();
  await expect(page).toHaveURL(/#more\/profile$/);
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("@responsive the calendar overview shows no Offen card without an open item", async ({ page, request }) => {
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  await page.route("**/api/briefing", (route) => route.fulfill({ json: { as_of: todayIn("UTC"), open_kinds: [], items: { missed_units: open(0, "#plan/overview"), infection_hint: { status: "unavailable" } } } }));
  const answered = page.waitForResponse("**/api/briefing");
  await page.goto("/#plan/overview");
  await answered;
  await page.waitForFunction(() => state.initialStateLoaded);
  await expect(page.locator(".planned-day.is-today")).toHaveCount(1);
  await expect(page.locator("#planOffen")).toBeEmpty();
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
