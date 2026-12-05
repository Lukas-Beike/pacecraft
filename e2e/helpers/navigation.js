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

// After a reload the shown navigation has `count` items with fitting labels and the active panel has no outline.
async function expectFittingNavigation(page, count) {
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
  // The Coach item stays in the markup while the Coach is off, so only the shown items count.
  const items = page.locator(".desktop-nav:visible .nav-item:visible, .bottom-nav:visible .nav-item:visible");
  await expect(items).toHaveCount(count);
  for (const item of await items.all()) {
    const label = item.locator("span:visible");
    await expect(label).toBeVisible();
    const fit = await item.evaluate((element) => {
      const text = element.querySelector("span:not([hidden])");
      const box = element.getBoundingClientRect();
      const textBox = text.getBoundingClientRect();
      return { height: box.height, width: box.width, textFits: text.scrollWidth <= text.clientWidth + 1 && textBox.left >= box.left - 1 && textBox.right <= box.right + 1 };
    });
    expect(fit.height).toBeGreaterThanOrEqual(44);
    expect(fit.width).toBeGreaterThanOrEqual(44);
    expect(fit.textFits).toBe(true);
  }
}

// Each [name, hash, panel] item is a hash link that opens and focuses its panel; a hash of a removed route
// opens `fallback` ([hash pattern, panel]) and replaces the address.
async function expectNavigationLinks(page, items, fallback) {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  await expect(page.locator("html")).toHaveAttribute("lang", "de");
  await expect(page.locator("svg.icon-sprite")).toHaveCount(1);
  for (const [name, hash, panel] of items) {
    const item = page.locator(`.desktop-nav:visible .nav-item[aria-label="${name}"], .bottom-nav:visible .nav-item[aria-label="${name}"]`);
    await expect(item, name).toHaveAttribute("href", hash);
    await item.click();
    await expect(page).toHaveURL(new RegExp(`${hash}$`));
    await expect(page.locator(`#${panel}`)).toHaveClass(/active/);
    await expect(page.locator(`#${panel}`)).toBeFocused();
    await expect(item).toHaveAttribute("aria-current", "page");
  }
  for (const removed of ["#today", "#activities", "#planned", "#analysis/history"]) {
    await page.goto(`/${removed}`);
    await expect(page).toHaveURL(fallback[0]);
    await expect(page.locator(`#${fallback[1]}`)).toHaveClass(/active/);
  }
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

module.exports = { expectEachRouteRenderedOnce, expectFittingNavigation, expectMoreSegmentsFit, expectNavigationLinks, openMore };
