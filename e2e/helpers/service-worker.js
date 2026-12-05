"use strict";

const { expect } = require("@playwright/test");

const loads = (page) => page.evaluate(() => Number(sessionStorage.getItem("e2e-loads")));

// Opens the app on `hash` under a service worker that controlled the page from its load, as on every visit after
// the first, and counts the page loads. `ready` is the element that shows once the view is drawn: the Kalender's
// panel by default, the Coach's composer in a Coach spec.
async function controlledApp(page, { hash = "#plan/overview", ready = "#workoutsPanel" } = {}) {
  await page.addInitScript(() => sessionStorage.setItem("e2e-loads", String(Number(sessionStorage.getItem("e2e-loads") || 0) + 1)));
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto(`/${hash}`);
  await expect(page.locator("#appShell")).toBeVisible();
  // The first install takes control of the open page without reloading it.
  await expect.poll(() => page.evaluate(() => Boolean(navigator.serviceWorker.controller))).toBe(true);
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 500)));
  expect(await loads(page)).toBe(1);
  await page.reload();
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator(ready)).toBeVisible();
  expect(await page.evaluate(() => Boolean(navigator.serviceWorker.controller))).toBe(true);
  expect(await loads(page)).toBe(2);
}

module.exports = { controlledApp, loads };
