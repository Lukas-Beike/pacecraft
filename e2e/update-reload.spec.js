const { test, expect } = require("@playwright/test");
const { expandConnections } = require("./helpers/connections");
const { controlledApp, loads } = require("./helpers/service-worker");

// The event a new worker's skipWaiting and clients.claim cause in the open page.
async function replaceWorker(page) {
  await page.evaluate(() => navigator.serviceWorker.dispatchEvent(new Event("controllerchange")));
}

test("a service worker update reloads an idle page once", async ({ page }) => {
  await controlledApp(page);
  const reloaded = page.waitForEvent("load");
  await replaceWorker(page);
  await reloaded;
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("#authLoading")).toBeHidden();
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 500)));
  expect(await loads(page)).toBe(3);
});

async function openYazioForm(page) {
  await page.goto("/#more/connections");
  await expect(page.locator("#appShell")).toBeVisible();
  await expandConnections(page, ["yazio"]);
  await expect(page.locator("#cred-yazio_email")).toBeVisible();
}

const settle = (page) => page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 500)));

// The press reaches the save: the credential form shows the server error and is emptied,
// so no credential lingers in the DOM.
const credentialSaved = async (page, field) => {
  await expect(page.locator("#cred-error-yazio")).toHaveText("fixture");
  await expect(page.locator(field)).toHaveValue("");
};

for (const [name, open, field, save, value, saved] of [
  ["Yazio form", openYazioForm, "#cred-yazio_email", "#cred-submit-yazio", "athlet@example.test", credentialSaved],
]) {
  test(`@responsive a service worker update keeps a typed ${name} value while focus leaves and the save button is pressed`, async ({ page }) => {
    await controlledApp(page);
    await page.route("**/api/settings/credentials", (route) => route.fulfill({ status: 400, json: { error: "fixture" } }));
    await open(page);
    const before = await loads(page);
    await page.locator(field).fill(value);
    await replaceWorker(page);
    // Pressing the save button moves focus away first; the click follows the press.
    // Centred, so the press cannot land on the fixed navigation instead.
    await page.locator(save).evaluate((button) => button.scrollIntoView({ block: "center" }));
    const box = await page.locator(save).boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await settle(page);
    await expect(page.locator(field)).toHaveValue(value);
    expect(await loads(page)).toBe(before);
    await page.mouse.up();
    await settle(page);
    await saved(page, field, value);
    expect(await loads(page)).toBe(before);
  });
}
