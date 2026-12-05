const { test, expect } = require("@playwright/test");
const { showCalendarDay } = require("./helpers/ui");
const { openBlockedStrengthUnits } = require("./helpers/calendar");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

test("@responsive a strength unit says why it does not reach Garmin and offers the fix", async ({ page, request }) => {
  test.setTimeout(180_000);
  const { markedDates, posted } = await openBlockedStrengthUnits(page, request);
  // The two marked units can sit in different weeks of the week view.
  await showCalendarDay(page, markedDates[0]);
  const blocked = page.locator(".planned-garmin-blocked").filter({ hasText: "Keine Kraftstruktur – nicht an Garmin gesendet" }).first();
  await blocked.evaluate((element) => {
    for (let node = element.parentElement; node; node = node.parentElement) if (node.tagName === "DETAILS" && !node.classList.contains("planned-entry")) node.open = true;
  });
  await blocked.scrollIntoViewIfNeeded();
  await expect(blocked).toBeVisible();
  // With the in-app Coach off (the fixture's default) no hand-over button is offered; coach-handoff.spec.js checks it with the Coach on.
  await expect(blocked.getByRole("button", { name: "Mit Coach besprechen" })).toHaveCount(0);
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
