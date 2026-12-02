const { test, expect } = require("@playwright/test");
const { showCalendarDay } = require("./helpers/ui");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

test("@responsive a strength unit says why it does not reach Garmin and offers the fix", async ({ page, request }) => {
  test.setTimeout(180_000);
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  // The demo has no future strength unit; mark the first future one as a
  // free-text and the second as an unmatched strength unit in the response.
  let marked = [];
  let markedDates = [];
  const changes = [
    { sport: "strength", push_blocked: { garmin: "no_structure" }, push_unmapped: [] },
    { sport: "strength", push_blocked: { garmin: "unmapped" }, push_unmapped: [{ index: 0, name: "Kabelrudern eng", suggestions: ["V-grip Cable Row", "Seated Cable Row"] }] },
  ];
  const mark = (node, ids) => {
    if (Array.isArray(node)) node.forEach((item) => mark(item, ids));
    else if (node && typeof node === "object") {
      const index = ids.indexOf(node.local_id);
      if (index >= 0 && "push_pending" in node) Object.assign(node, changes[index]);
      Object.values(node).forEach((value) => mark(value, ids));
    }
  };
  // Bootstrap and the calendar reload both carry the planned units.
  await page.route(/\/api\/(bootstrap|plan)(\?|$)/, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    if (!marked.length) {
      const today = new Date().toISOString().slice(0, 10);
      const units = (body.planned || []).filter((unit) => unit.local_id && unit.push_pending && String(unit.date || "") > today).slice(0, 2);
      marked = units.map((unit) => unit.local_id);
      markedDates = units.map((unit) => String(unit.date).slice(0, 10));
    }
    mark(body, marked);
    await route.fulfill({ status: response.status(), contentType: "application/json", body: JSON.stringify(body) });
  });
  const posted = [];
  await page.route("**/api/planned-units/*/garmin-exercise", async (route) => {
    posted.push(JSON.parse(route.request().postData() || "{}"));
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ status: "local" }) });
  });
  await page.goto("/#plan/overview");
  await page.waitForFunction(() => state.initialStateLoaded);
  expect(marked).toHaveLength(2);
  // The two marked units can sit in different weeks of the week view.
  await showCalendarDay(page, markedDates[0]);
  const blocked = page.locator(".planned-garmin-blocked").filter({ hasText: "Keine Kraftstruktur – nicht an Garmin gesendet" }).first();
  await blocked.evaluate((element) => {
    for (let node = element.parentElement; node; node = node.parentElement) if (node.tagName === "DETAILS" && !node.classList.contains("planned-entry")) node.open = true;
  });
  await blocked.scrollIntoViewIfNeeded();
  await expect(blocked).toBeVisible();
  const coach = blocked.getByRole("button", { name: "Mit Coach besprechen" });
  await expect(coach).toBeVisible();
  expect((await coach.boundingBox()).height).toBeGreaterThanOrEqual(32);
  await showCalendarDay(page, markedDates[1]);
  const unmapped = page.locator(".planned-garmin-blocked").filter({ hasText: "Keine Garmin-Übung: Kabelrudern eng" }).first();
  await unmapped.scrollIntoViewIfNeeded();
  const card = unmapped.locator("xpath=ancestor::div[contains(@class,'planned-card')]/details");
  const wasOpen = await card.evaluate((element) => element.open);
  await unmapped.getByRole("button", { name: "V-grip Cable Row" }).click();
  await expect.poll(() => posted.length).toBe(1);
  expect(posted[0]).toMatchObject({ exercise_index: 0, garmin_exercise: "V-grip Cable Row" });
  expect(posted[0].expected_payload_hash).toBeTruthy();
  // The week is rebuilt after the pick; keyboard focus stays in the card, not on the page body.
  await expect.poll(() => page.evaluate(() => Boolean(document.activeElement?.closest(".planned-card")))).toBe(true);
  // Focus returns to the picked chip or the summary, never to another exercise's chip.
  expect(["", "garmin:0:V-grip Cable Row"]).toContain(await page.evaluate(() => document.activeElement?.dataset.action || ""));
  // A chip beside the card keeps the card as it was.
  expect(await card.evaluate((element) => element.open)).toBe(wasOpen);
  // Any other catalogue name goes through the field, without the Coach (#4404 G9).
  const other = page.getByRole("textbox", { name: "Andere Garmin-Übung für Kabelrudern eng" }).first();
  await other.fill("Seated Cable Row");
  await other.press("Enter");
  await expect.poll(() => posted.length).toBe(2);
  expect(posted[1]).toMatchObject({ exercise_index: 0, garmin_exercise: "Seated Cable Row" });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
