const { test, expect } = require("@playwright/test");
const AxeBuilder = require("@axe-core/playwright").default;
const { KEY_EXPIRING, KEY_REJECTED, openStart, showKeyNotice, showNotices } = require("./helpers/status-strip");

// Playwright's messages for a request whose page went away (#3449).
const GONE = /Response has been disposed|response that was navigated away from|Target page, context or browser has been closed/;

// The strip runs on the start view of the fixture, the Tagebuch.

test("@responsive offline and a sync error show one strip", async ({ page, context }) => {
  await openStart(page);
  await showNotices(page);
  await context.setOffline(true);
  const strip = page.locator("#statusStrip");
  await expect(strip).toBeVisible();
  // Offline explains the rest, so it leads; the sync error is behind the count.
  await expect(strip.locator(".status-strip-main .status-strip-text")).toContainText("Offline");
  await expect(strip.locator(".status-strip-main .status-strip-text")).not.toContainText("Intervals.icu");
  await expect(strip.locator(".status-strip-more")).toContainText("+1 Hinweis");
  await expect(page.locator(".status-strip:visible")).toHaveCount(1);
  for (const gone of ["#statusCard", "#connectivityNotice", "#providerAttentionBanner", "#setupBanner"]) await expect(page.locator(gone)).toHaveCount(0);
  const box = await strip.boundingBox();
  expect(box.height).toBeLessThanOrEqual(120);
  expect((await new AxeBuilder({ page }).include("#statusStrip").analyze()).violations).toEqual([]);
  await context.setOffline(false);
  await expect(strip.locator(".status-strip-main .status-strip-text")).toContainText("Synchronisierung benötigt Aufmerksamkeit");
});

test("@responsive +N Hinweise opens the other notices and closes again", async ({ page, context }) => {
  await openStart(page);
  await showNotices(page);
  await showKeyNotice(page, KEY_EXPIRING);
  await context.setOffline(true);
  const strip = page.locator("#statusStrip");
  const more = strip.locator(".status-strip-more");
  await expect(more).toContainText("+2 Hinweise");
  await expect(more).toHaveAttribute("aria-expanded", "false");
  await expect(strip.locator("#statusStripList")).toBeHidden();
  await more.click();
  await expect(more).toHaveAttribute("aria-expanded", "true");
  const items = strip.locator("#statusStripList li:visible");
  await expect(items).toHaveCount(2);
  await expect(items.nth(0)).toContainText("Synchronisierung benötigt Aufmerksamkeit");
  await expect(items.nth(1)).toContainText("Garmin-Anbindung");
  await expect(items.nth(1).getByRole("link", { name: "Anbindungen öffnen" })).toHaveAttribute("href", "#more/connections");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await more.click();
  await expect(strip.locator("#statusStripList")).toBeHidden();
  await context.setOffline(false);
});

test("@responsive offline names how old the shown data is", async ({ page, context }) => {
  await openStart(page);
  await page.evaluate(() => { state.dataStandAt = Date.now() - 12 * 60_000; });
  await context.setOffline(true);
  await expect(page.locator("#statusStrip .status-strip-main .status-strip-text")).toContainText("Stand vor 12 min");
  await context.setOffline(false);
});

test("@responsive an expiring and a rejected Garmin key are notices of the strip", async ({ page }) => {
  await openStart(page);
  await showNotices(page, { syncError: null });
  await showKeyNotice(page, KEY_EXPIRING);
  const strip = page.locator("#statusStrip");
  await expect(strip).toHaveAttribute("data-level", "warning");
  await expect(strip.locator(".status-strip-main .status-strip-text")).toContainText("läuft in 3 Tagen ab");
  await expect(strip).toHaveAttribute("role", "status");
  await showKeyNotice(page, KEY_REJECTED);
  await expect(strip).toHaveAttribute("data-level", "critical");
  await expect(strip).toHaveAttribute("role", "alert");
  await expect(strip.locator(".status-strip-main .status-strip-text")).toContainText("Personal-API-Schlüssel abgelehnt");
  await showNotices(page);
  await expect(strip.locator(".status-strip-more")).toContainText("+1 Hinweis");
});

// #4736: "Ausblenden" hides the connection banner on this device for 4 hours; another problem shows it at once.
test.describe("connection banner acknowledgement", () => {
  // The bootstrap JSON carries the problems, so every render and every reload sees them; the service worker would
  // answer without the route (#3842).
  test.use({ serviceWorkers: "block" });

  const garmin = { provider: "garmin", label: "Garmin", area: "activities", state: "error", error_code: "invalid_configuration", configured: true };
  const wahoo = { provider: "wahoo", label: "Wahoo", area: "activities", state: "error", error_code: "auth_required", configured: true };

  async function withProblems(page, problems) {
    await page.route("**/api/bootstrap*", async (route) => {
      // The tests reload: a read still in flight then needs no answer (#5077, as #3449).
      try {
        const response = await route.fetch();
        const body = await response.json();
        body.provider_freshness = [...(body.provider_freshness || []).filter((item) => !["garmin", "wahoo"].includes(item.provider)), ...problems.list];
        await route.fulfill({ response, json: body });
      } catch (error) {
        if (!GONE.test(String(error))) throw error;
      }
    });
  }

  test("@responsive Ausblenden hides the banner on this device until another problem comes", async ({ page }) => {
    const problems = { list: [garmin] };
    await withProblems(page, problems);
    await openStart(page);
    const text = page.locator("#statusStrip .status-strip-main .status-strip-text");
    await expect(text).toContainText("Anbindung benötigt Aufmerksamkeit");
    await page.locator("#statusStrip").getByRole("button", { name: "Ausblenden für 4 Stunden" }).click();
    await expect(page.locator("#statusStrip")).not.toContainText("Anbindung benötigt Aufmerksamkeit");
    // Another page, a refresh of the same problem and a reload keep it hidden; the connection card keeps the error.
    await page.evaluate(() => { location.hash = "more/connections"; });
    await page.evaluate(() => renderProviderAttention(state.data));
    await expect(page.locator("#freshness-garmin")).toContainText("Ungültige Konfiguration");
    await expect(page.locator("#statusStrip")).not.toContainText("Anbindung benötigt Aufmerksamkeit");
    await page.reload();
    await page.waitForFunction(() => state.initialStateLoaded);
    await expect(page.locator("#freshness-garmin")).toContainText("Ungültige Konfiguration");
    await expect(page.locator("#statusStrip")).not.toContainText("Anbindung benötigt Aufmerksamkeit");
    // An additional problem shows the banner again at once.
    problems.list = [garmin, wahoo];
    await page.reload();
    await page.waitForFunction(() => state.initialStateLoaded);
    await expect(text).toContainText("2 Anbindungen benötigen manuelles Eingreifen.");
  });
});

test("@responsive a toast sits at the bottom edge of the screen", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => state.initialStateLoaded);
  await page.evaluate(() => toast("Aktualisierung fehlgeschlagen", true));
  const toast = page.locator("#toast.show");
  await expect(toast).toBeVisible();
  const toastBox = await toast.boundingBox();
  expect(page.viewportSize().height - (toastBox.y + toastBox.height)).toBeLessThan(40);
});

test("@responsive a low screen keeps the strip to one line", async ({ page }) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await openStart(page, 390);
  await showNotices(page, { syncError: null });
  await showKeyNotice(page, KEY_EXPIRING);
  const strip = page.locator("#statusStrip");
  const more = strip.locator(".status-strip-more");
  // Warnings only show as a count; the text is behind it.
  await expect(strip.locator(".status-strip-main .status-strip-text")).toBeHidden();
  await expect(more).toHaveText("1 Hinweis", { useInnerText: true });
  expect((await strip.boundingBox()).height).toBeLessThanOrEqual(56);
  await more.click();
  await expect(strip.locator("#statusStripList li:visible")).toHaveCount(1);
  await expect(strip.locator("#statusStripList li .status-strip-text")).toBeVisible();
  await more.click();
  // A critical notice stays readable on one line.
  await showNotices(page);
  const text = strip.locator(".status-strip-main .status-strip-text");
  await expect(text).toBeVisible();
  await expect(text).toContainText("Synchronisierung benötigt Aufmerksamkeit");
  expect((await strip.boundingBox()).height).toBeLessThanOrEqual(56);
});

