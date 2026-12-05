// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");
const { captureReadFixture, installReadFixture, openReadyApp: ready } = require("./read-fixture");

let fixture;
test.beforeAll(async ({ request }) => { fixture = await captureReadFixture(request); });
test.beforeEach(async ({ page }) => { await installReadFixture(page, fixture); });

test("a Coach message sent without a connection returns to the composer and survives a reload @responsive", async ({ page, context }) => {
  await ready(page);
  await page.evaluate(() => { location.hash = "coach"; });
  const input = page.locator("#messageInput");
  await expect(input).toBeVisible();
  await context.setOffline(true);
  await input.fill("Dieser Satz wurde ohne Verbindung geschrieben.");
  await page.getByRole("button", { name: "Senden", exact: true }).click();
  await expect(page.locator("#toast")).toContainText("Keine Verbindung – nicht gesendet.");
  await expect(input).toHaveValue("Dieser Satz wurde ohne Verbindung geschrieben.");
  await expect(page.locator("#coachWorking")).toHaveCount(0);
  await expect(page.locator("#messages")).not.toContainText("Verbindung unterbrochen");
  await context.setOffline(false);
  await page.reload();
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("#messageInput")).toHaveValue("Dieser Satz wurde ohne Verbindung geschrieben.");
});
