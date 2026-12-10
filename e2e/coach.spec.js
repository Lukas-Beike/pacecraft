const { test, expect } = require("@playwright/test");
const { AxeBuilder } = require("@axe-core/playwright");
const { openMoreSection } = require("./helpers/navigation");

// [view, panel, route]: Mehr opens on its Profil section.
const navigation = [
  ["Ernährung", "nutritionPanel", "nutrition/diary"],
  ["Mehr", "profilePanel", "more/profile"],
];

async function openAuthenticatedApp(page) {
  await page.goto("/");
  const loginDialog = page.locator("#loginDialog");
  await expect(loginDialog).toBeHidden();
  await expect(page.locator("#appShell")).toBeVisible();
}

function installBrowserGuards(page) {
  const browserErrors = [];
  page.on("console", (message) => {
    if (message.type() === "error") browserErrors.push(`console: ${message.text()}`);
  });
  page.on("pageerror", (error) => browserErrors.push(`page: ${error.message}`));
  return browserErrors;
}

async function expectNoBrowserErrorsOrOverflow(page, browserErrors) {
  expect(browserErrors, "browser console/page errors").toEqual([]);
  const overflow = await page.evaluate(() => ({
    document: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
    body: document.body.scrollWidth > document.body.clientWidth + 1,
  }));
  expect(overflow, "horizontal overflow").toEqual({ document: false, body: false });
}

test.describe("critical browser states", { tag: "@responsive" }, () => {
  test("login, main views, dialog and profile form state", async ({ page }, testInfo) => {
    const browserErrors = installBrowserGuards(page);
    const authenticatedState = await page.context().storageState();
    await page.context().clearCookies();
    await page.goto("/#more/profile");
    await expect(page.locator("#loginDialog")).toBeVisible();
    await expect(page.getByRole("heading", { name: "Anmelden" })).toBeVisible();
    await expect(page.getByLabel("Passwort", { exact: true })).toBeEditable();
    await expect(page.getByRole("button", { name: "Anmelden" })).toBeEnabled();
    await page.context().addCookies(authenticatedState.cookies);
    await page.reload();
    await expect(page.locator("#loginDialog")).toBeHidden();
    await expect(page.locator("#appShell")).toBeVisible();
    await expect(page.locator("#profilePanel")).toHaveClass(/active/);
    await expect(page).toHaveURL(/#more\/profile$/);
    await expect(page.locator("#profilePanel")).toBeFocused();
    await expect(page.locator(".dirty-indicator")).toHaveCount(1);
    const hiddenIndicators = await page.locator(".dirty-indicator").evaluateAll((nodes) => nodes.every((node) => node.hidden));
    expect(hiddenIndicators).toBe(true);
    // From the Mehr page the back link leads to the Tagebuch; the Mehr menu opens its sections again.
    const back = page.getByRole("link", { name: "← Ernährung" });
    await expect(back).toHaveAttribute("href", "#nutrition/diary");
    await back.click();
    await expect(page.locator("#nutritionPanel")).toHaveClass(/active/);
    await expect(page).toHaveURL(/#nutrition\/diary$/);
    await expect(page.locator("#moreMenuButton")).toHaveAttribute("aria-haspopup", "dialog");
    await openMoreSection(page, "Profil");
    await expect(page).toHaveURL(/#more\/profile$/);
    await page.goBack();
    await expect(page.locator("#nutritionPanel")).toHaveClass(/active/);
    await expect(page).toHaveURL(/#nutrition\/diary$/);
    await openMoreSection(page, "Profil");
    await expect(page.locator("#profilePanel")).toHaveClass(/active/);
    await expect(page).toHaveURL(/#more\/profile$/);
    // The removed training routes open the Tagebuch.
    for (const removed of ["#analysis/performance", "#plan/overview", "#unknown-route"]) {
      await page.goto(`/${removed}`);
      await expect(page.locator("#nutritionPanel")).toHaveClass(/active/);
      await expect(page).toHaveURL(/#nutrition\/diary$/);
    }

    const settingsNav = page.locator(".more-area > .more-segment-nav");
    await openMoreSection(page, "Profil");
    await expect(page).toHaveURL(/#more\/profile$/);
    await expect(page.locator("#profilePanel")).toHaveClass(/active/);
    await settingsNav.getByRole("link", { name: "Anbindungen", exact: true }).focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#more\/connections$/);
    await expect(page.locator('[data-more-segment-panel="connections"]').first()).toBeVisible();
    await page.getByRole("link", { name: "← Ernährung" }).focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#nutrition\/diary$/);
    await openMoreSection(page, "Profil");
    await expect(page).toHaveURL(/#more\/profile$/);
    await expect(page.locator('[data-more-segment-panel="connections"]').first()).toBeHidden();
    await expect(settingsNav.getByRole("link", { name: "Daten & Datenschutz" })).toHaveCount(0);
    await settingsNav.getByRole("link", { name: "Betrieb & Diagnose", exact: true }).click();
    await expect(page).toHaveURL(/#more\/operations$/);
    await expect(page.locator('[data-more-segment-panel="operations"]').first()).toBeVisible();
    await settingsNav.getByRole("link", { name: "Profil", exact: true }).click();
    await expect(page).toHaveURL(/#more\/profile$/);
    await expect(page.locator("#profilePanel")).toHaveClass(/active/);
    await expect(page.locator("#profileForm")).toBeVisible();

    await page.getByRole("link", { name: "← Ernährung" }).click();
    await expect(page).toHaveURL(/#nutrition\/diary$/);
    await expect(page.getByRole("heading", { name: "Ernährung", exact: true })).toBeVisible();
    await page.locator(".plan-segment-nav").getByRole("link", { name: "Produkte", exact: true }).click();
    await expect(page).toHaveURL(/#nutrition\/products$/);
    await page.goto("/#nutrition");
    await expect(page.locator("#nutritionPanel")).toHaveClass(/active/);
    await expect(page).toHaveURL(/#nutrition$/);

    await expect(page.getByRole("link", { name: "Heute", exact: true })).toHaveCount(0);

    const undersizedTargets = await page.locator(".panel.active button:visible, .panel.active a:visible, .panel.active input:visible, .panel.active textarea:visible, .panel.active select:visible, .panel.active summary:visible").evaluateAll((nodes) => nodes
      .filter((node) => !node.closest("[hidden]"))
      .filter((node) => node.getBoundingClientRect().width < 44 || node.getBoundingClientRect().height < 44)
      .map((node) => ({ tag: node.tagName, id: node.id, text: node.textContent.trim().slice(0, 40) })));
    expect(undersizedTargets, "visible touch targets below 44 CSS pixels").toEqual([]);

    await page.screenshot({ path: testInfo.outputPath("nutrition-core.png"), fullPage: true });
    await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    // The first visible control of the area stays reachable at a large text size.
    const segment = page.locator("#nutritionPanel .plan-segment-nav").getByRole("link", { name: "Tagebuch", exact: true });
    await segment.scrollIntoViewIfNeeded();
    await expect(segment).toBeInViewport();
    await page.evaluate(() => { document.documentElement.style.fontSize = ""; });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.locator("#moreMenuButton").focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("#moreMenuDialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.locator("#nutritionPanel")).toHaveClass(/active/);

    await page.goto("/#more/profile");
    await expect(page.locator("#profilePanel")).toHaveClass(/active/);
    // Every profile section starts closed (#2262).
    await page.locator("#profileForm > details.profile-section").first().locator(":scope > summary").click();
    const profileName = page.locator("#profileForm").getByLabel("Name", { exact: true });
    await profileName.fill("Fixture Athlete");
    await expect(page.locator("#profileDirtyIndicator")).toBeVisible();
    await expect(page.getByRole("button", { name: "Profil speichern" })).toBeEnabled();

    await expectNoBrowserErrorsOrOverflow(page, browserErrors);
  });

  test("core views satisfy WCAG AA checks", async ({ page }, testInfo) => {
    const browserErrors = installBrowserGuards(page);
    const authenticatedState = await page.context().storageState();
    await page.context().clearCookies();
    await page.goto("/");
    await expect(page.locator("#loginDialog")).toBeVisible();
    const loginResults = await new AxeBuilder({ page })
      .include("#loginDialog")
      .withTags(["wcag2a", "wcag2aa"])
      .analyze();
    expect(loginResults.violations, "Login accessibility violations").toEqual([]);
    await page.context().addCookies(authenticatedState.cookies);
    await openAuthenticatedApp(page);
    const manifest = await page.request.get("/manifest.webmanifest");
    expect(manifest.ok()).toBe(true);
    expect(await manifest.json()).toMatchObject({ id: "/", scope: "/", start_url: "/", display: "standalone" });
    if (await page.evaluate(() => window.isSecureContext && "serviceWorker" in navigator)) {
      await expect.poll(() => page.evaluate(async () => (await navigator.serviceWorker.ready).active?.state)).toBe("activated");
    }

    for (const [label, panelId, route] of navigation) {
      await page.evaluate((target) => AppRouter.navigate(target, { historyMode: "push" }), route);
      await expect(page.locator(`#${panelId}`)).toHaveClass(/active/);
      const results = await new AxeBuilder({ page })
        .include(`#${panelId}`)
        .withTags(["wcag2a", "wcag2aa"])
        .analyze();
      expect(results.violations, `${label} accessibility violations`).toEqual([]);
    }
    // The open Mehr menu is a dialog outside the panels.
    await page.evaluate(() => AppRouter.navigate("nutrition/diary", { historyMode: "push" }));
    await page.locator("#moreMenuButton").click();
    await expect(page.locator("#moreMenuDialog")).toBeVisible();
    const menuResults = await new AxeBuilder({ page }).include("#moreMenuDialog").withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(menuResults.violations, "Mehr menu accessibility violations").toEqual([]);
    await page.keyboard.press("Escape");

    await expectNoBrowserErrorsOrOverflow(page, browserErrors);
    await page.screenshot({ path: testInfo.outputPath("settings-core.png"), fullPage: true });
  });

  test("inactive panels stay hidden and compact labels remain readable", async ({ page }) => {
    const browserErrors = installBrowserGuards(page);
    await openAuthenticatedApp(page);
    await expect(page.locator("#nutritionPanel")).toHaveClass(/active/);
    const panelState = await page.locator("main .panel").evaluateAll((panels) => panels.map((panel) => ({
      id: panel.id,
      active: panel.classList.contains("active"),
      display: getComputedStyle(panel).display,
    })));
    expect(panelState.filter((panel) => !panel.active && panel.display !== "none"), "inactive panels must not leak into the active view").toEqual([]);
    await expectNoBrowserErrorsOrOverflow(page, browserErrors);
  });
});
