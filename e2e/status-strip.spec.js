const { test, expect } = require("@playwright/test");
const AxeBuilder = require("@axe-core/playwright").default;

// #1784: one status strip instead of stacked banners, ranked by severity.
const THRESHOLDS = { stale_after_days: 56, sdk_failure: null, items: [{ label: "FTP Rad", value_text: "250 W", source_label: "Lokal", age_days: 70, reason: "stale" }] };

// Tests use a tall screen unless they check the low-screen layout (under 500 px height).
async function openCoach(page, height = 800) {
  await page.setViewportSize({ width: page.viewportSize().width, height });
  await page.goto("/#coach");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => state.initialStateLoaded);
}

// Sets the notices through the data the real render reads, so a later render keeps them.
async function showNotices(page, { coachError = "Das OpenAI-Guthaben ist aufgebraucht.", thresholds = null } = {}) {
  await page.evaluate(({ coachError: error, thresholds: warnings }) => {
    state.data.sync = { ...state.data.sync, last_error: error };
    state.data.threshold_warnings = warnings;
    renderStatus(state.data);
  }, { coachError, thresholds });
}

test("@responsive offline, a Coach error and the missing Intervals.icu key show one strip", async ({ page, context }) => {
  await openCoach(page);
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
  await openCoach(page);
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
  await openCoach(page);
  await page.evaluate(() => { state.dataStandAt = Date.now() - 12 * 60_000; });
  await context.setOffline(true);
  await expect(page.locator("#statusStrip .status-strip-main .status-strip-text")).toContainText("Stand vor 12 min");
  await context.setOffline(false);
});

test("@responsive a stale threshold and a rejected Garmin key are notices of the strip", async ({ page }) => {
  await openCoach(page);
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

test("@responsive a low screen keeps the strip to one line and the composer to one row", async ({ page }) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await openCoach(page, 390);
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
  const [input, send] = await Promise.all([page.locator("#messageInput").boundingBox(), page.locator("#sendButton").boundingBox()]);
  expect(send.y).toBeLessThan(input.y + input.height);
  expect(send.x).toBeGreaterThan(input.x + input.width - 1);
  const messages = await page.locator("#messages").boundingBox();
  expect(messages.height).toBeGreaterThanOrEqual(100);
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
  await openCoach(page);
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
