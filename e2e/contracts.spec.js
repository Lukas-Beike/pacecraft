const { test, expect } = require("./helpers/today");
const { captureReadFixture, installReadFixture } = require("./read-fixture");

let fixture;
test.beforeAll(async ({ request }) => { fixture = await captureReadFixture(request); });
test.beforeEach(async ({ page }) => { await installReadFixture(page, fixture); });

async function ready(page) {
  // These UI contracts don't exercise the SSE transport; abort it before the
  // app starts so closed browser contexts don't hold fixture server slots.
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => state.loadPromise === null)).toBe(true);
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  await page.evaluate(() => {
    if (state.stateEventSource) {
      state.stateEventSource.onmessage = null;
      state.stateEventSource.onerror = null;
      state.stateEventSource.close();
      state.stateEventSource = null;
    }
  });
  await page.evaluate(async () => {
    await state.loadPromise?.catch(() => {});
    state.pendingLoads.clear();
  });
  await expect.poll(() => page.evaluate(() => state.loadPromise === null)).toBe(true);
}

test("appearance choice updates the theme and survives reload on this device", { tag: "@responsive" }, async ({ page }) => {
  await ready(page);
  await page.getByRole("link", { name: "Mehr", exact: true }).click();
  await page.locator(".more-area > .more-segment-nav").getByRole("link", { name: "App", exact: true }).click();
  await page.locator("#appearanceSelect").getByRole("radio", { name: "Hell", exact: true }).check();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expect.poll(() => page.locator('meta[name="theme-color"]').getAttribute("content")).toBe("#f4f5f6");
  await page.reload();
  await expect(page.locator("#appearanceSelect").getByRole("radio", { name: "Hell", exact: true })).toBeChecked();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
});

test("profile invalid JSON and incomplete success preserve the dirty draft", async ({ page }) => {
  await ready(page);
  await page.goto("/#more/profile");
  // Every profile section starts closed (#2262).
  await page.locator("#profileForm > details.profile-section").first().locator(":scope > summary").click();
  for (const body of ["{", "<html>proxy error</html>", "{}"] ) {
    await page.route("**/api/profile", (route) => route.request().method() === "PUT"
      ? route.fulfill({ status: 200, contentType: "application/json", body }) : route.continue());
    await page.locator("#profileForm").getByLabel("Name", { exact: true }).fill("Unsaved fixture athlete");
    await page.getByRole("button", { name: "Profil speichern", exact: true }).click();
    await expect(page.locator("#profileDirtyIndicator")).toBeVisible();
    await expect(page.locator("#profileForm").getByLabel("Name", { exact: true })).toHaveValue("Unsaved fixture athlete");
    await expect(page.locator("#toast")).not.toContainText("Athletenprofil gespeichert");
    await page.unroute("**/api/profile");
  }
});

test("fresh service worker keeps the current shell available offline", async ({ page }) => {
  await ready(page);
  await page.evaluate(() => navigator.serviceWorker.ready);
  // The cache name is stamped by the server, so the served worker names it.
  const worker = await (await page.request.get("/service-worker.js")).text();
  const cacheName = worker.match(/const CACHE = "(pacecraft-[0-9a-f]{10})";/)[1];
  expect(await page.evaluate(() => caches.keys())).toEqual([cacheName]);
  // Every stamped asset reference of the shell is in the fresh cache.
  expect(await page.evaluate(async (name) => {
    const cached = new Set((await (await caches.open(name)).keys()).map((request) => new URL(request.url).pathname + new URL(request.url).search));
    const refs = [...document.querySelectorAll("script[src], link[rel~=stylesheet][href], link[rel~=icon][href], link[rel=apple-touch-icon][href]")]
      .map((element) => new URL(element.src || element.href).pathname + new URL(element.src || element.href).search);
    return { refs: refs.length, missing: refs.filter((ref) => !cached.has(ref)) };
  }, cacheName)).toEqual({ refs: expect.any(Number), missing: [] });
  await expect.poll(() => page.evaluate(() => Boolean(localStorage.getItem("coach-state-snapshot")))).toBe(true);
  // Offline means no API at all: the read fixture's routes answer without the network, so the calendar
  // route's start load would succeed, end the snapshot start and store the state again on reload.
  await page.unroute("**/api/**");
  await page.context().setOffline(true);
  try {
    // The device snapshot starts the cached shell without the server.
    await page.reload();
    await expect(page.locator("#appShell")).toBeVisible();
    await expect(page.locator("#loginDialog")).not.toBeVisible();
    // Without stored data the offline start offers the login instead.
    await page.evaluate(() => localStorage.clear());
    await page.reload();
    await expect(page.locator("#loginDialog")).toBeVisible();
    await expect(page.locator("#loginPassword")).toBeEditable();
    expect(await page.evaluate(async () => {
      const names = await caches.keys();
      const cacheName = names.find((name) => /^pacecraft-[0-9a-f]{10}$/.test(name));
      const cache = await caches.open(cacheName);
      return (await cache.keys()).some((request) => new URL(request.url).pathname.startsWith("/api/"));
    })).toBe(false);
  } finally { await page.context().setOffline(false); }
});

test("JSON errors retain status, reason and retry delay", async ({ page }) => {
  await ready(page);
  await page.route("**/api/fixture-error", (route) => route.fulfill({ status: 429, headers: { "Retry-After": "7" }, json: { error: "Synthetic rate limit", reason: "rate_limited" } }));
  const errors = await page.evaluate(async () => {
    const results = [];
    for (const invoke of [() => AppApi.request("/api/fixture-error", { method: "POST", body: "{}" })]) {
      try { await invoke(); }
      catch (error) { results.push({ status: error.status, reason: error.reason, retryAfter: error.retryAfter, message: error.message }); }
    }
    return results;
  });
  expect(errors).toHaveLength(1);
  for (const error of errors) {
    expect(error).toMatchObject({ status: 429, reason: "rate_limited", retryAfter: 7 });
    expect(error.message).toContain("7 Sekunden");
  }
});

