const { test, expect } = require("@playwright/test");
const { expectEachRouteRenderedOnce, expectMoreButton, expectMoreMenuDialog, expectMoreMenuLinks } = require("./helpers/navigation");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

test("@responsive each hash navigation renders its target once", async ({ page }) => {
  await expectEachRouteRenderedOnce(page, ["nutrition", "more"]);
});

test("@responsive the app opens on the Tagebuch, shows no Coach surface and calls no Coach route", async ({ page }) => {
  // #4404: the in-app Coach is gone; a call to one of its routes would be a regression.
  await page.route("**/api/state/events*", (route) => route.abort());
  const coachCalls = [];
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (/^\/api\/(chat|coach)\/|^\/api\/context-preview$|^\/api\/settings\/(model|thinking-level|service-tier|automatic-turns)$/.test(pathname)) coachCalls.push(pathname);
  });
  const consoleErrors = [];
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  await expect(page).toHaveURL(/#nutrition\/diary$/);
  await expect(page.locator("#moreMenuDialog").getByRole("link", { name: "Coach" })).toHaveCount(0);
  await expect(page.locator("#chatPanel")).toBeHidden();
  await page.goto("/#coach");
  await expect(page).toHaveURL(/#nutrition\/diary$/);
  await expect(page.locator("#nutritionPanel")).toBeVisible();
  await page.goto("/#more/coach");
  await expect(page).toHaveURL(/#more\/connections$/);
  await expect(page.locator('[data-more-segment="coach"]')).toBeHidden();
  await expect(page.locator('[data-more-segment="connections"]')).toBeVisible();
  await page.goto("/#more/app");
  await expect(page.locator("#coachAutomaticTurns")).toBeHidden();
  await page.goto("/#nutrition/products");
  await expect(page.locator("#nutritionProductManual")).toBeVisible();
  await expect(page.locator("#nutritionLabelButton")).toBeHidden();
  await page.evaluate(() => document.activeElement?.blur());
  await page.keyboard.press("Alt+Digit2");
  await expect(page.locator("#moreMenuDialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.keyboard.press("Alt+Digit3");
  // A negative check: there is no third entry, so a wrong jump has the time a route change takes.
  await page.waitForTimeout(500);
  await expect(page).toHaveURL(/#nutrition/);
  await expect(page.locator("#moreMenuDialog")).toBeHidden();
  // A reload starts cold again: its first load must not read the chat either.
  await page.reload();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  expect(coachCalls).toEqual([]);
  expect(consoleErrors.filter((text) => /409|Conflict/.test(text))).toEqual([]);
});

test("@responsive the logout button only appears in Betrieb & Diagnose", async ({ page }) => {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  for (const segment of ["app", "connections"]) {
    await page.goto(`/#more/${segment}`);
    await expect(page.locator(`#settingsPanel [data-more-segment-panel="${segment}"]`).first()).toBeVisible();
    await expect(page.locator("#logoutButton"), segment).toBeHidden();
  }
  await page.goto("/#more/operations");
  await expect(page.locator("#logoutButton")).toBeVisible();
  // The version sits in the settings, not in the header.
  await expect(page.locator("#settingsAppVersion")).toHaveText(/^v\d+\.\d+\.\d+/);
  await expect(page.locator("header.topbar")).not.toContainText(/PRIVATER TRAININGSBEREICH|v\d+\.\d+\.\d+/);
  await expect(page.locator("#privacyExportButton")).toBeHidden();
  await page.evaluate(() => document.querySelectorAll('details[data-more-segment-panel="operations"]').forEach((section) => { section.open = true; }));
  await expect(page.locator("#privacyExportButton")).toBeVisible();
});

test("@responsive the Ernährung header holds the Mehr button, no bar or rail exists and no panel has an outline after reload", async ({ page }) => {
  await expectMoreButton(page);
});

test("@responsive each Mehr menu row is a stable hash link that opens and focuses its section", async ({ page }) => {
  // A hash of a removed route opens the Tagebuch, the start view, and replaces the address.
  await expectMoreMenuLinks(page, [
    ["Profil", "#more/profile", "profilePanel"],
    ["Anbindungen", "#more/connections", "settingsPanel"],
    ["App", "#more/app", "settingsPanel"],
    ["Betrieb & Diagnose", "#more/operations", "settingsPanel"],
  ], [/#nutrition\/diary$/, "nutritionPanel"]);
});

test("@responsive the Mehr menu is a modal sheet that traps the focus and closes on Esc and a tap on the scrim", async ({ page }) => {
  await expectMoreMenuDialog(page);
});

test("@responsive Alt+1 opens Ernährung and Alt+2 the Mehr menu outside text fields, both are listed in App", async ({ page }) => {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  // Alt+2 opens the Mehr menu from any view; Alt+1 returns to the Tagebuch (#2812, #4881).
  const menu = page.locator("#moreMenuDialog");
  await expect(page.locator("#moreMenuButton")).toHaveAttribute("aria-keyshortcuts", "Alt+2");
  await expect(page.locator("#moreBackLink")).toHaveAttribute("aria-keyshortcuts", "Alt+1");
  await page.keyboard.press("Alt+Digit2");
  await expect(menu).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  await page.evaluate(async () => { await AppRouter.navigate("more/app", { historyMode: "replace" }); });
  // From a Mehr page the sheet opens over a focused segment link; a row still moves the focus to its panel.
  await page.locator('.more-segment-nav a[data-more-segment="profile"]:visible').focus();
  await page.keyboard.press("Alt+Digit2");
  await expect(menu).toBeVisible();
  await menu.getByRole("link", { name: "Anbindungen", exact: true }).click();
  await expect(page).toHaveURL(/#more\/connections$/);
  await expect(page.locator("#settingsPanel")).toBeFocused();
  await page.evaluate(() => document.activeElement?.blur());
  await page.keyboard.press("Alt+Digit1");
  await expect(page).toHaveURL(/#nutrition\/diary$/);
  await expect(menu).toBeHidden();
  // Typing keeps the view; Ctrl+Alt (AltGr) types characters and switches nothing.
  await page.evaluate(async () => { await AppRouter.navigate("nutrition/products", { historyMode: "replace" }); });
  const search = page.locator("#nutritionProductQuery");
  await search.focus();
  await page.keyboard.press("Alt+Digit2");
  await search.blur();
  await page.keyboard.press("Control+Alt+Digit2");
  // An open dialog or popover menu keeps the view behind it; an open tooltip does not.
  const probe = (role) => page.evaluate((kind) => {
    const layer = document.body.appendChild(document.createElement(kind === "dialog" ? "dialog" : "div"));
    layer.id = "shortcutProbe";
    if (kind === "dialog") return layer.showModal();
    layer.setAttribute("role", kind);
    layer.popover = "manual";
    layer.showPopover();
  }, role);
  for (const role of ["dialog", "menu"]) {
    await probe(role);
    await page.keyboard.press("Alt+Digit2");
    await page.evaluate(() => document.getElementById("shortcutProbe").remove());
  }
  await expect(page).toHaveURL(/#nutrition/);
  await expect(menu).toBeHidden();
  await probe("tooltip");
  await page.keyboard.press("Alt+Digit2");
  await expect(menu).toBeVisible();
  await page.keyboard.press("Escape");
  await page.evaluate(async () => { document.getElementById("shortcutProbe").remove(); await AppRouter.navigate("more/app", { historyMode: "replace" }); });
  const help = page.locator(".shortcut-help");
  if ((page.viewportSize()?.width || 0) < 768) {
    await expect(help).toBeHidden();
    return;
  }
  await help.locator("summary").click();
  await expect(help.locator("dt:visible")).toHaveText(["Alt+1", "Alt+2"]);
  await expect(help.locator("dd:visible")).toHaveText(["Ernährung", "Mehr"]);
});

test("@responsive Betrieb & Diagnose lists the release changes from the image as plain text, a build without them keeps the version line", async ({ page }) => {
  const releases = [
    // The newest release without Changelog lines is left out; the last one with them opens (#4175).
    { version: null, after: "2.1.16", commits: [] },
    { version: "2.1.16", commits: [] },
    { version: "2.1.15", commits:["feat(nutrition): meal filter (#2853)", "fix(sync): keeps the error", "docs(spec): <img src=x onerror=\"window.injected=1\">"] },
    { version: "2.1.14", commits: ["feat(body): skinfold zones (#2839)"] },
  ];
  let served = true;
  // The context route also answers the service worker's request after the reload.
  await page.context().route("**/changelog.json", (route) => (served ? route.fulfill({ json: { releases } }) : route.fulfill({ status: 404, body: "" })));
  await page.goto("/#more/operations");
  const changelog = page.locator(".release-changelog");
  await expect(changelog.locator(":scope > summary")).toHaveText(/^Version v\d+\.\d+\.\d+ · Änderungen$/);
  // The newest release is open; older ones are collapsed (#2899).
  await expect(changelog.locator(":scope > h4")).toHaveText(["Version 2.1.15", "Neu", "Behoben"]);
  await expect(changelog.locator(":scope > ul").first()).toHaveText("nutrition: meal filter");
  await changelog.locator(":scope > details > summary", { hasText: "Technik (1)" }).click();
  await expect(changelog.getByText("spec: <img src=x onerror=\"window.injected=1\">")).toBeVisible();
  expect(await page.evaluate(() => window.injected)).toBeUndefined();
  // Older releases sit, each collapsed, under one collapsed "Frühere Versionen (n)".
  const earlier = changelog.locator(":scope > details", { has: page.locator(":scope > summary", { hasText: "Frühere Versionen (1)" }) });
  await earlier.locator(":scope > summary").click();
  await expect(earlier.locator(":scope > details > summary")).toHaveText(["Version 2.1.14"]);
  // Every summary of the changelog is a 44 px target on the phone (#3935).
  if (page.viewportSize().width <= 480) {
    const heights = await changelog.locator("summary").evaluateAll((nodes) => nodes.map((node) => Math.round(node.getBoundingClientRect().height)));
    expect(Math.min(...heights)).toBeGreaterThanOrEqual(44);
  }
  await expect(changelog.getByText("body: skinfold zones")).toBeHidden();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  // Without any lines, one neutral line instead of an empty section.
  releases.splice(0, releases.length, { version: "2.1.16", commits: [] });
  await page.reload();
  await expect(changelog.locator(":scope > p")).toHaveText("Keine Änderungen vermerkt");
  await expect(changelog.locator("ul, details")).toHaveCount(0);
  served = false;
  await page.reload();
  await expect(page.locator("#settingsAppVersion")).toHaveText(/^v\d+\.\d+\.\d+/);
  await expect(page.locator(".release-changelog")).toHaveCount(0);
});

// #3935 X-04: the first Tab stop skips the navigation; the link must not reach the hash router.
test("@responsive the skip link moves the focus to the content and keeps the route", async ({ page }) => {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  // It leads the tab order: no focusable element comes before it.
  const first = await page.evaluate(() => {
    const tabbable = [...document.querySelectorAll("a[href], button:not([disabled]), input:not([disabled]), select, textarea, summary, [tabindex]:not([tabindex='-1'])")].filter((element) => element.getClientRects().length);
    return `${tabbable[0]?.tagName}.${tabbable[0]?.className}`;
  });
  expect(first, "first tab stop").toBe("A.skip-link");
  const link = page.getByRole("link", { name: "Zum Inhalt springen" });
  await link.focus();
  await expect(link).toBeFocused();
  await expect(link).toBeInViewport();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main")).toBeFocused();
  expect(new URL(page.url()).hash).toBe("#nutrition/diary");
});

// #3935 G-11: the page heading does not move when a short view replaces a long one.
test("@responsive the page heading stays at one height between tabs on a wide screen", async ({ page, request }) => {
  test.skip(page.viewportSize().width < 1100, "the desktop grid");
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  // The status strip is no part of this measure and may join at any moment.
  await page.evaluate(() => document.querySelector("#statusStrip").style.setProperty("display", "none", "important"));
  const heights = [];
  for (const route of ["nutrition/diary", "nutrition/fuelling", "nutrition/week", "nutrition/body", "nutrition/products", "more/app", "more/connections"]) {
    await page.evaluate((target) => AppRouter.navigate(target, { historyMode: "replace" }), route);
    const panel = await page.evaluate((target) => AppNavigation.routes[target], route);
    // The Mehr pages share one heading beside the panels.
    const scope = route.startsWith("more/") ? `#${panel}.active, .more-area > .section-heading` : `#${panel}.active`;
    const title = page.locator(`:is(${scope}) h2:visible`).first();
    await expect(title).toBeVisible();
    heights.push(await title.evaluate((heading) => {
      const box = heading.getBoundingClientRect();
      let parents = "";
      for (let node = heading.parentElement; node && node.tagName !== "BODY" && parents.split(">").length < 6; node = node.parentElement) parents += `${node.tagName.toLowerCase()}#${node.id}.${String(node.className).split(" ")[0]}(${getComputedStyle(node).display},${Math.round(node.getBoundingClientRect().top + globalThis.scrollY)})>`;
      return Math.round(box.top + globalThis.scrollY) + (parents && box.top + globalThis.scrollY > 200 ? ` [${parents}]` : "");
    }));
  }
  // The tabs differ by a few px of their own heading margin; before the fix a short view sat 110 to 240 px lower.
  expect(Math.max(...heights.map((top) => parseInt(top, 10))) - Math.min(...heights.map((top) => parseInt(top, 10))), `heading tops ${heights.join(", ")}`).toBeLessThanOrEqual(12);
});
