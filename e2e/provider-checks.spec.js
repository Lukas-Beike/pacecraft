const { test, expect } = require("@playwright/test");
const { expandConnections } = require("./helpers/connections");

// Playwright's messages for a request whose page went away (#3449).
const GONE = /Response has been disposed|response that was navigated away from|Target page, context or browser has been closed/;
const result = (page, provider) => page.locator(`[data-check-result="${provider}"]`);
const button = (page, provider) => page.locator(`[data-check-button="${provider}"]`);

test("@responsive provider cards run an explicit check and keep it separate from sync labels", async ({ page }, testInfo) => {
  const providers = {
    intervals: { status: "unchecked", checked_at: null },
    garmin: { status: "not_configured", checked_at: null },
    wahoo: { status: "not_configured", checked_at: null },
  };
  const checks = [];
  await page.route("**/api/providers/connections", (route) => route.fulfill({ json: { providers } }));
  await page.route("**/api/providers/*/check", (route) => {
    const provider = route.request().url().split("/").at(-2);
    checks.push(provider);
    providers[provider] = provider === "intervals"
      ? { status: "auth_failed", checked_at: "2026-01-01T12:00:00Z", guidance: "Anmeldung abgelehnt – API-Schlüssel und Athlete-ID prüfen" }
      : { status: "success", checked_at: "2026-01-01T12:00:00Z" };
    return route.fulfill({ json: providers[provider] });
  });
  await page.goto("/#more/connections");
  await expect(page.locator("#appShell")).toBeVisible();
  await expandConnections(page);
  await expect(result(page, "intervals")).toHaveText("Verbindung: nicht geprüft");
  await expect(button(page, "garmin")).toBeDisabled();
  await button(page, "intervals").click();
  await expect(result(page, "intervals")).toContainText("Anmeldung abgelehnt");
  expect(checks).toEqual(["intervals"]);
  await result(page, "intervals").locator("xpath=ancestor::details[1]").screenshot({ path: testInfo.outputPath("provider-check.png") });
  providers.intervals = { status: "unchecked", checked_at: null };
  await page.evaluate(() => loadProviderChecks());
  await expect(result(page, "intervals")).toHaveText("Verbindung: nicht geprüft");
});

test("@responsive Intervals.icu shows the server's last read after a reload and checks nothing", async ({ page }) => {
  let intervals = { configured: true, state: "configured", running: false, last_error: null, last_used_at: null };
  const posts = [];
  await page.route("**/api/bootstrap**", async (route) => {
    // The test reloads: a read still in flight then needs no answer (#5077, as #3449).
    try {
      const response = await route.fetch();
      await route.fulfill({ json: { ...(await response.json()), intervals } });
    } catch (error) {
      if (!GONE.test(String(error))) throw error;
    }
  });
  await page.route("**/api/providers/connections", (route) => route.fulfill({ json: { providers: { intervals: { status: "unchecked", checked_at: null } } } }));
  page.on("request", (request) => { if (request.method() === "POST") posts.push(request.url()); });
  await page.goto("/#more/connections");
  await expect(page.locator("#appShell")).toBeVisible();
  await expandConnections(page, ["intervals"]);
  await expect(page.locator("#intervalsConnectionStatus")).toHaveText("Nicht geprüft");
  // The calendar read succeeded: connected without a check.
  intervals = { ...intervals, state: "connected", last_used_at: "2026-09-01T08:00:00+00:00" };
  await page.reload();
  await expandConnections(page, ["intervals"]);
  await expect(page.locator("#intervalsConnectionStatus")).toHaveText("Verbunden");
  await expect(page.locator("#intervalsConnectionDetail")).toContainText("Letzte Aktualisierung");
  intervals = { ...intervals, state: "error" };
  await page.reload();
  await expandConnections(page, ["intervals"]);
  await expect(page.locator("#intervalsConnectionStatus")).toHaveText("Fehler");
  await expect(page.locator("#intervalsConnectionDetail")).toHaveText("Letzter Abruf fehlgeschlagen");
  expect(posts.filter((url) => url.includes("/check"))).toEqual([]);
});
