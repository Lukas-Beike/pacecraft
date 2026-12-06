const { test, expect } = require("@playwright/test");
const AxeBuilder = require("@axe-core/playwright").default;
const { THRESHOLDS, openStart, showNotices } = require("./helpers/status-strip");

// The strip runs on the start view of the fixture, the Kalender with the in-app Coach off (#4598); the composer
// beside a critical notice is checked in coach-layout.spec.js.

test("@responsive offline, a Coach error and the missing Intervals.icu key show one strip", async ({ page, context }) => {
  await openStart(page);
  await showNotices(page);
  await context.setOffline(true);
  const strip = page.locator("#statusStrip");
  await expect(strip).toBeVisible();
  // Offline explains the rest, so it leads; the Coach error is behind the count.
  await expect(strip.locator(".status-strip-main .status-strip-text")).toContainText("Offline");
  await expect(strip.locator(".status-strip-main .status-strip-text")).not.toContainText("Intervals.icu");
  await expect(strip.locator(".status-strip-more")).toContainText("+1 Hinweis");
  await expect(page.locator(".status-strip:visible")).toHaveCount(1);
  for (const gone of ["#statusCard", "#connectivityNotice", "#providerAttentionBanner", "#setupBanner"]) await expect(page.locator(gone)).toHaveCount(0);
  const box = await strip.boundingBox();
  expect(box.height).toBeLessThanOrEqual(120);
  expect((await new AxeBuilder({ page }).include("#statusStrip").analyze()).violations).toEqual([]);
  await context.setOffline(false);
  await expect(strip.locator(".status-strip-main .status-strip-text")).toContainText("Coach benötigt Aufmerksamkeit");
});

test("@responsive +N Hinweise opens the other notices and closes again", async ({ page, context }) => {
  await openStart(page);
  await showNotices(page, { thresholds: THRESHOLDS });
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
  await expect(items.nth(0)).toContainText("Coach benötigt Aufmerksamkeit");
  await expect(items.nth(1)).toContainText("Schwellenwerte prüfen");
  await expect(items.nth(1).getByRole("link", { name: "Prüfen" })).toHaveAttribute("href", "#more/profile");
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

test("@responsive a stale threshold and a rejected Garmin key are notices of the strip", async ({ page }) => {
  await openStart(page);
  await showNotices(page, { coachError: null, thresholds: THRESHOLDS });
  const strip = page.locator("#statusStrip");
  await expect(strip).toHaveAttribute("data-level", "warning");
  await expect(strip.locator(".status-strip-main .status-strip-text")).toContainText("FTP Rad 250 W · Lokal · 70 Tage alt");
  await expect(strip).toHaveAttribute("role", "status");
  await page.evaluate(() => renderProviderAttention({ garmin: { personal_api: { configured: true, state: "rejected" } }, provider_freshness: [] }));
  await expect(strip).toHaveAttribute("data-level", "critical");
  await expect(strip).toHaveAttribute("role", "alert");
  await expect(strip.locator(".status-strip-main .status-strip-text")).toContainText("Personal-API-Schlüssel abgelehnt");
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
      const response = await route.fetch();
      const body = await response.json();
      body.provider_freshness = [...(body.provider_freshness || []).filter((item) => !["garmin", "wahoo"].includes(item.provider)), ...problems.list];
      await route.fulfill({ response, json: body });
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

test("@responsive a toast never covers the navigation", async ({ page }) => {
  await page.goto("/#plan/overview");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => state.initialStateLoaded);
  await page.evaluate(() => toast("Aktualisierung fehlgeschlagen", true));
  const toast = page.locator("#toast.show");
  await expect(toast).toBeVisible();
  const toastBox = await toast.boundingBox();
  const bottomNav = page.locator(".bottom-nav");
  if (await bottomNav.isVisible()) {
    expect(toastBox.y + toastBox.height).toBeLessThanOrEqual((await bottomNav.boundingBox()).y);
  } else {
    const nav = await page.locator(".desktop-nav").boundingBox();
    expect(toastBox.x).toBeGreaterThanOrEqual(nav.x + nav.width);
    expect(page.viewportSize().height - (toastBox.y + toastBox.height)).toBeLessThan(40);
  }
});

test("@responsive a low screen keeps the strip to one line", async ({ page }) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await openStart(page, 390);
  await showNotices(page, { coachError: null, thresholds: THRESHOLDS });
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
  await showNotices(page, { thresholds: THRESHOLDS });
  const text = strip.locator(".status-strip-main .status-strip-text");
  await expect(text).toBeVisible();
  await expect(text).toContainText("Coach benötigt Aufmerksamkeit");
  expect((await strip.boundingBox()).height).toBeLessThanOrEqual(56);
});

test("@responsive due equipment is one notice of the strip that opens Mehr › Ausrüstung", async ({ page }) => {
  // The athlete's items, as the Ausrüstung view reads them; the archived one stays quiet (#2809).
  const equipment = {
    items: [
      { id: "shoe", name: "Pegasus 40", kind: "shoes", sport: "run", status: "active", lifetime_target_km: 800, usage: { distance_km: 912, maintenance_due: false } },
      { id: "chain", name: "Kette", kind: "component", sport: "ride", status: "active", lifetime_target_km: 3000, usage: { distance_km: 400, maintenance_due: true } },
      { id: "old", name: "Alter Schuh", kind: "shoes", sport: "run", status: "archived", lifetime_target_km: 500, usage: { distance_km: 900 } },
    ],
    garmin_items: [], assignments: [], sensors: [],
  };
  let reads = 0;
  await page.route("**/api/analysis/training-records", (route) => { reads += 1; return route.fulfill({ json: { equipment } }); });
  await openStart(page);
  const strip = page.locator("#statusStrip");
  await expect(strip).toHaveAttribute("data-level", "warning");
  await expect(strip).toContainText("Pegasus 40: Ziel überschritten +1");
  await expect(strip).not.toContainText("Alter Schuh");
  // A narrow screen folds a warning into its "1 Hinweis" button.
  const more = strip.locator(".status-strip-more");
  if (await more.isVisible()) await more.click();
  await strip.getByRole("link", { name: "Ansehen" }).filter({ visible: true }).first().click();
  await expect(page).toHaveURL(/#more\/equipment$/);
  await expect(page.locator("#equipmentItems")).toContainText("Pegasus 40");
  // The notice and the Ausrüstung view share one read of the same state.
  await page.evaluate(() => renderStatus(state.data));
  expect(reads).toBe(1);
});

test("the equipment notice reads only after the Coach view's own reads finished (#2966)", async ({ page }) => {
  const equipment = {
    items: [{ id: "shoe", name: "Pegasus 40", kind: "shoes", sport: "run", status: "active", lifetime_target_km: 800, usage: { distance_km: 912 } }],
    garmin_items: [], assignments: [], sensors: [],
  };
  let reads = 0;
  await page.route("**/api/analysis/training-records", (route) => { reads += 1; return route.fulfill({ json: { equipment } }); });
  // One of the start's own reads answers late, as a slow read on a long history would. Not the chat:
  // a cold start gets its messages with the bootstrap (#4434).
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  await page.route("**/api/feedback", async (route) => { await held; await route.continue(); });
  await page.goto("/#coach");
  await page.waitForFunction(() => state.data && !state.replaceDataOnLoad);
  // Past the idle callback and its 2 s fallback, the read still waits for the view.
  await page.waitForTimeout(2500);
  expect(reads).toBe(0);
  release();
  await expect(page.locator("#statusStrip")).toContainText("Pegasus 40: Ziel überschritten");
  expect(reads).toBe(1);
});
