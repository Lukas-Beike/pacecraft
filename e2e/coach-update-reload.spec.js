// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");
const { controlledApp, loads } = require("./helpers/service-worker");

// The event a new worker's skipWaiting and clients.claim cause in the open page.
const replaceWorker = (page) => page.evaluate(() => navigator.serviceWorker.dispatchEvent(new Event("controllerchange")));

test("a service worker update keeps a typed draft and reloads once it is cleared", async ({ page }) => {
  await controlledApp(page, { hash: "#coach", ready: "#messageInput" });
  const input = page.locator("#messageInput");
  await input.fill("Entwurf für später");
  await replaceWorker(page);
  await input.press("End");
  await input.pressSequentially("!");
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 500)));
  await expect(input).toHaveValue("Entwurf für später!");
  expect(await loads(page)).toBe(2);
  const reloaded = page.waitForEvent("load");
  await input.fill("");
  await reloaded;
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("#messageInput")).toHaveValue("");
  expect(await loads(page)).toBe(3);
});
