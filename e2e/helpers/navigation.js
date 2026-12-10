"use strict";

const { expect } = require("@playwright/test");
const { contrastRatio } = require("./ui");

// Checks shared by the navigation spec (the in-app Coach off, as in production) and the Coach's own
// navigation spec (Coach on): they differ in the routes and the number of tabs only (#4598).

// Each route opens once: the route is rendered exactly once per hash change.
async function expectEachRouteRenderedOnce(page, routes) {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  await page.evaluate(() => {
    globalThis.__routeRenderCounts = {};
    document.addEventListener("app:route-rendered", (event) => {
      const route = event.detail?.route;
      if (route) globalThis.__routeRenderCounts[route] = (globalThis.__routeRenderCounts[route] || 0) + 1;
    });
  });
  for (const route of routes) {
    await page.evaluate(async (nextRoute) => {
      const changed = new Promise((resolve) => globalThis.addEventListener("hashchange", resolve, { once: true }));
      const rendered = new Promise((resolve) => document.addEventListener("app:route-rendered", resolve, { once: true }));
      globalThis.location.hash = nextRoute;
      await changed;
      await rendered;
    }, route);
    expect(await page.evaluate((name) => globalThis.__routeRenderCounts[name] || 0, route)).toBe(1);
  }
}

// After a reload the active panel has no outline, the Mehr button is a 44 px target in the Ernährung header and
// neither a bottom bar nor a side rail exists any more (#4881).
async function expectMoreButton(page) {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await page.reload();
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  const panel = page.locator(".panel.active");
  await expect(panel).toBeFocused();
  const outline = await panel.evaluate((element) => {
    const { outlineStyle, outlineWidth } = getComputedStyle(element);
    return { outlineStyle, outlineWidth };
  });
  expect(outline.outlineStyle === "none" || Number.parseFloat(outline.outlineWidth) === 0).toBe(true);
  await expect(page.locator(".bottom-nav, .desktop-nav, .nav-item")).toHaveCount(0);
  const button = page.locator("#nutritionPanel .section-heading #moreMenuButton");
  await expect(button).toBeVisible();
  await expect(button).toHaveAccessibleName("Mehr");
  const box = await button.boundingBox();
  expect(box.width).toBeGreaterThanOrEqual(44);
  expect(box.height).toBeGreaterThanOrEqual(44);
  // The content uses the whole screen: nothing is fixed to the bottom edge.
  expect(await page.evaluate(() => [...document.querySelectorAll("body *")].some((node) => getComputedStyle(node).position === "fixed" && node.getClientRects().length && node.getBoundingClientRect().bottom >= innerHeight - 1 && node.closest("dialog") === null && node.id !== "toast"))).toBe(false);
}

// Each [name, hash, panel] row of the Mehr menu is a hash link that opens and focuses its section; the back link
// of Mehr returns to the Tagebuch; a hash of a removed route opens `fallback` ([hash pattern, panel]) and
// replaces the address.
async function expectMoreMenuLinks(page, items, fallback) {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  await expect(page.locator("html")).toHaveAttribute("lang", "de");
  await expect(page.locator("svg.icon-sprite")).toHaveCount(1);
  const dialog = page.locator("#moreMenuDialog");
  const button = page.locator("#moreMenuButton");
  for (const [name, hash, panel] of items) {
    await button.click();
    await expect(dialog.getByRole("heading", { name: "Mehr" })).toBeVisible();
    const row = dialog.getByRole("link", { name, exact: true });
    await expect(row, name).toHaveAttribute("href", hash);
    await row.click();
    await expect(dialog).toBeHidden();
    await expect(page).toHaveURL(new RegExp(`${hash}$`));
    await expect(page.locator(`#${panel}`)).toHaveClass(/active/);
    await expect(page.locator(`#${panel}`)).toBeFocused();
    const back = page.getByRole("link", { name: "← Ernährung" });
    await expect(back).toBeVisible();
    await back.click();
    await expect(page).toHaveURL(/#nutrition\/diary$/);
    await expect(page.locator("#nutritionPanel")).toBeFocused();
    // The browser's back button returns to the section just left.
    await page.goBack();
    await expect(page).toHaveURL(new RegExp(`${hash}$`));
    await expect(page.locator(`#${panel}`)).toHaveClass(/active/);
    await page.goForward();
    await expect(page).toHaveURL(/#nutrition\/diary$/);
  }
  for (const removed of ["#today", "#activities", "#planned", "#analysis/history"]) {
    await page.goto(`/${removed}`);
    await expect(page).toHaveURL(fallback[0]);
    await expect(page.locator(`#${fallback[1]}`)).toHaveClass(/active/);
  }
}

// The Mehr menu is a modal sheet: Tab stays inside, Esc and a tap on the scrim close it, and the focus returns
// to the button.
async function expectMoreMenuDialog(page) {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  const dialog = page.locator("#moreMenuDialog");
  const button = page.locator("#moreMenuButton");
  await expect(dialog).toBeHidden();
  await button.click();
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("link")).toHaveText(["Profil", "Anbindungen", "App", "Betrieb & Diagnose"]);
  // Every row is a full-width 44 px target.
  for (const row of await dialog.getByRole("link").all()) {
    const box = await row.boundingBox();
    const sheet = await dialog.boundingBox();
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(box.width).toBeGreaterThan(sheet.width * 0.8);
  }
  await expect(dialog.getByRole("link", { name: "Profil", exact: true })).toBeFocused();
  for (let step = 0; step < 6; step += 1) {
    await page.keyboard.press("Tab");
    // The page behind is inert: the focus cycles through the sheet (and the browser's own controls), never into it.
    expect(await page.evaluate(() => Boolean(document.activeElement?.closest("#main, .skip-link")))).toBe(false);
  }
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(button).toBeFocused();
  await button.click();
  await expect(dialog).toBeVisible();
  // The scrim lies above the sheet: a click at the top edge of the screen hits the dialog's backdrop.
  await page.mouse.click(10, 10);
  await expect(dialog).toBeHidden();
  await expect(button).toBeFocused();
  // A tap on the sheet itself keeps it open.
  await button.click();
  await dialog.getByRole("heading", { name: "Mehr" }).click();
  await expect(dialog).toBeVisible();
}

// Opens a Mehr section ("Profil", "Anbindungen", "App", "Betrieb & Diagnose") the way the athlete does: through
// the Mehr button of Ernährung and its menu, after the back link when another page is open (#4881).
async function openMoreSection(page, name) {
  const button = page.locator("#moreMenuButton");
  if (!(await button.isVisible())) await page.getByRole("link", { name: "← Ernährung" }).click();
  await button.click();
  await page.locator("#moreMenuDialog").getByRole("link", { name, exact: true }).click();
}

// Opens a segment of Mehr and waits for the first state load.
async function openMore(page, segment) {
  await page.goto(`/#more/${segment}`);
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => state.initialStateLoaded);
}

// Mehr keeps its title and marks the active area, and on a phone all `count` segment links show without scrolling.
async function expectMoreSegmentsFit(page, count) {
  for (const segment of ["profile", "connections", "operations"]) {
    await openMore(page, segment);
    const area = page.locator(".more-area");
    await expect(area.getByRole("heading", { level: 2 })).toHaveText("Mehr");
    const nav = area.locator(":scope > .more-segment-nav");
    const active = nav.locator("a.active");
    await expect(active).toHaveCount(1);
    const colors = await active.evaluate((node) => ({ color: getComputedStyle(node).color, background: getComputedStyle(node).backgroundColor }));
    expect(contrastRatio(colors.color, colors.background)).toBeGreaterThanOrEqual(4.5);
    const navBox = await nav.boundingBox();
    const activeBox = await active.boundingBox();
    expect(activeBox.x).toBeGreaterThanOrEqual(navBox.x - 1);
    expect(activeBox.x + activeBox.width).toBeLessThanOrEqual(navBox.x + navBox.width + 1);
    if (page.viewportSize().width < 1100) {
      expect(await nav.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
      const links = nav.locator("a:visible");
      await expect(links).toHaveCount(count);
      for (const link of await links.all()) {
        await expect(link).toBeInViewport();
        const box = await link.boundingBox();
        expect(box.x).toBeGreaterThanOrEqual(navBox.x - 1);
        expect(box.x + box.width).toBeLessThanOrEqual(navBox.x + navBox.width + 1);
        expect(box.height).toBeGreaterThanOrEqual(44);
      }
    }
  }
}

module.exports = { expectEachRouteRenderedOnce, expectMoreButton, expectMoreMenuDialog, expectMoreMenuLinks, expectMoreSegmentsFit, openMore, openMoreSection };
