const { expect } = require("@playwright/test");

// Browser contract tests reuse freshly generated read-only API projections.
// Runtime smoke tests remain on the real HTTP/SQLCipher path in coach.spec.js.
const paths = ["/api/bootstrap?local=1", "/api/chat/history?limit=100", "/api/activities?limit=250", "/api/plan?local=1", "/api/weather?local=1", "/api/library?limit=100", "/api/performance", "/api/feedback", "/api/profile", "/api/chat/status", "/api/sync/status"];

async function captureReadFixture(request) {
  const data = new Map();
  for (const path of paths) {
    // The chat routes answer 409 coach_off while the in-app Coach is off (the fixture's default, #4598): the
    // bootstrap, read first, says so, and the page then makes no chat read to project.
    if (path.startsWith("/api/chat/") && data.get("/api/bootstrap")?.coach?.in_app === false) continue;
    const response = await request.get(path);
    if (!response.ok()) throw new Error(`Fixture projection unavailable: ${path} (${response.status()})`);
    data.set(path.split("?")[0], await response.json());
  }
  return data;
}

async function installReadFixture(page, data) {
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() === "GET" && data.has(path)) {
      await route.fulfill({ json: data.get(path) });
    } else await route.continue();
  });
}

// Opens the app on the projections and waits until its state has loaded.
async function openReadyApp(page) {
  // The SSE transport is irrelevant to these checks; abort it so it does not hold fixture slots.
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => state.loadPromise === null)).toBe(true);
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
}

module.exports = { captureReadFixture, installReadFixture, openReadyApp };
