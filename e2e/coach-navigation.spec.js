// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");
const { expectEachRouteRenderedOnce, expectFittingNavigation, expectMoreSegmentsFit, expectNavigationLinks, openMore } = require("./helpers/navigation");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

// The Coach's share of the navigation checks; navigation.spec.js runs the rest with the Coach off.

test("@responsive the Coach route renders its target once", async ({ page }) => {
  await expectEachRouteRenderedOnce(page, ["more", "coach"]);
});

test("@responsive the logout button is not in Coach & Modell", async ({ page }) => {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/#more/coach");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  await expect(page.locator('#settingsPanel [data-more-segment-panel="coach"]').first()).toBeVisible();
  await expect(page.locator("#logoutButton")).toBeHidden();
});

test("@responsive Mehr with the Coach fits all six items without scrolling", async ({ page }) => {
  await expectMoreSegmentsFit(page, 6);
});

test("@responsive the OpenAI and Claude cards stand in Anbindungen and name their status in words", async ({ page }) => {
  await openMore(page, "connections");
  const cards = page.locator(".connection-cards > details.connection-card");
  await expect(cards.locator("summary strong")).toHaveText(["Garmin", "Wahoo", "Intervals.icu", "OpenAI", "Claude (Anthropic)", "MCP", "Yazio", "Gemeinsamer Kalender", "Open-Meteo"]);
  for (const provider of ["openai", "anthropic"]) {
    const chip = page.locator(`#connection-${provider} > summary .connection-chip`);
    await expect(chip).toBeVisible();
    expect(["Verbunden", "Nicht eingerichtet", "Fehler", "Nicht geprüft"]).toContain((await chip.textContent()).trim());
  }
});

test("@responsive the navigation with the Coach shows five fitting labels and no panel outline after reload", async ({ page }) => {
  await expectFittingNavigation(page, 5);
});

test("@responsive the Coach navigation item is a stable hash link that opens and focuses its panel", async ({ page }) => {
  // A hash of a removed route opens the Coach, the start view with the Coach on, and replaces the address.
  await expectNavigationLinks(page, [["Mehr", "#more", "profilePanel"], ["Coach", "#coach", "chatPanel"]], [/#coach$/, "chatPanel"]);
});

test("@responsive Alt+1 opens the Coach, typing in its field keeps the view and the shortcuts are listed in App", async ({ page }) => {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/#more");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  await page.keyboard.press("Alt+Digit1");
  await expect(page).toHaveURL(/#coach/);
  await expect(page.locator(".bottom-nav .nav-item[aria-current='page'], .desktop-nav .nav-item[aria-current='page']").first()).toHaveAttribute("aria-label", "Coach");
  await expect(page.locator(".desktop-nav .nav-item[aria-label='Coach']")).toHaveAttribute("aria-keyshortcuts", "Alt+1");
  // Typing keeps the view.
  await page.locator("#messageInput").focus();
  await page.keyboard.press("Alt+Digit2");
  await expect(page).toHaveURL(/#coach/);
  await page.locator("#messageInput").blur();
  await page.evaluate(async () => { await AppRouter.navigate("more/app", { historyMode: "replace" }); });
  const help = page.locator(".shortcut-help");
  if ((page.viewportSize()?.width || 0) < 768) {
    await expect(help).toBeHidden();
    return;
  }
  await help.locator("summary").click();
  await expect(help.locator("dt")).toHaveText(["Alt+1", "Alt+2", "Alt+3", "Alt+4", "Alt+5"]);
  await expect(help.locator("dd")).toHaveText(["Coach", "Kalender", "Analyse", "Ernährung", "Mehr"]);
});
