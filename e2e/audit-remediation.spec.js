const { test, expect } = require("@playwright/test");

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#loginDialog")).toBeHidden();
  await page.waitForFunction(() => state.initialStateLoaded);
});

test("profile edits made while saving remain dirty and visible", async ({ page }) => {
  await page.evaluate(() => {
    const original = window.fetch.bind(window);
    window.fetch = (url, options) => url === "/api/profile" && options?.method === "PUT"
      ? new Promise((resolve) => { window.releaseSave = () => resolve(new Response(options.body, { headers: { "Content-Type": "application/json" } })); })
      : original(url, options);
    const form = document.querySelector("#profileForm");
    form.elements.name.value = "Submitted name";
    state.profileDirty = true;
    window.saveFinished = saveProfile({ preventDefault() {}, currentTarget: form });
  });
  await page.evaluate(() => {
    document.querySelector("#profileForm").elements.name.value = "New unsaved name";
    document.querySelector("#profileForm").dispatchEvent(new Event("input"));
    window.releaseSave();
  });
  await page.evaluate(() => window.saveFinished);
  expect(await page.evaluate(() => ({ dirty: state.profileDirty, name: document.querySelector("#profileForm").elements.name.value })))
    .toEqual({ dirty: true, name: "New unsaved name" });
});

