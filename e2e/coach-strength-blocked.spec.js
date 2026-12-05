// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");
const { showCalendarDay } = require("./helpers/ui");
const { openBlockedStrengthUnits } = require("./helpers/calendar");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

test("@responsive a strength unit without a Garmin structure offers Mit Coach besprechen as a button of at least 32 px", async ({ page, request }) => {
  test.setTimeout(180_000);
  const { markedDates } = await openBlockedStrengthUnits(page, request);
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
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
