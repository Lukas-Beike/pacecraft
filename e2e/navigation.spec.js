const { test, expect } = require("@playwright/test");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

test("@responsive each hash navigation renders its target once", async ({ page }) => {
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
  for (const route of ["plan", "nutrition", "analysis", "more", "coach"]) {
    await page.evaluate(async (nextRoute) => {
      const changed = new Promise((resolve) => globalThis.addEventListener("hashchange", resolve, { once: true }));
      const rendered = new Promise((resolve) => document.addEventListener("app:route-rendered", resolve, { once: true }));
      globalThis.location.hash = nextRoute;
      await changed;
      await rendered;
    }, route);
    expect(await page.evaluate((name) => globalThis.__routeRenderCounts[name] || 0, route)).toBe(1);
  }
});

test("@responsive with the in-app Coach off the app opens on the Kalender and shows no Coach surface", async ({ page }) => {
  // #4404: the state says the Coach is off; its 409 answers and the absence of
  // provider calls are covered by the Python suite.
  await page.route("**/api/state/events*", (route) => route.abort());
  // The page itself rewrites its bootstrap answer: no Playwright response body is read, so a navigation or
  // reload during a read can no longer dispose it (#4339, "Response has been disposed").
  await page.addInitScript(() => {
    const original = globalThis.fetch.bind(globalThis);
    globalThis.fetch = async (input, init) => {
      const response = await original(input, init);
      const url = typeof input === "string" ? input : input?.url || "";
      if (!response.ok || new URL(url, location.href).pathname !== "/api/bootstrap") return response;
      const data = await response.clone().json();
      return new Response(JSON.stringify({ ...data, coach: { in_app: false } }), { status: response.status, statusText: response.statusText, headers: response.headers });
    };
  });
  // No Coach route is called while it is off: each would be a 409 the browser logs as an error (2.2.50 walk).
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
  await expect(page).toHaveURL(/#plan\/overview$/);
  for (const item of await page.locator('.nav-item[data-route="coach"]').all()) await expect(item).toBeHidden();
  await expect(page.locator("#chatPanel")).toBeHidden();
  await page.goto("/#coach");
  await expect(page).toHaveURL(/#plan\/overview$/);
  await expect(page.locator("#workoutsPanel")).toBeVisible();
  await page.goto("/#more/coach");
  await expect(page).toHaveURL(/#more\/connections$/);
  await expect(page.locator('[data-more-segment="coach"]')).toBeHidden();
  await expect(page.locator('[data-more-segment="connections"]')).toBeVisible();
  for (const card of ["#connection-openai", "#connection-anthropic"]) await expect(page.locator(card)).toBeHidden();
  await page.goto("/#more/app");
  await expect(page.locator("#coachAutomaticTurns")).toBeHidden();
  await page.goto("/#nutrition/products");
  await expect(page.locator("#nutritionProductManual")).toBeVisible();
  await expect(page.locator("#nutritionLabelButton")).toBeHidden();
  // Alt+1 belongs to the hidden Coach tab: it keeps the view instead of jumping to the Kalender.
  await page.evaluate(() => document.activeElement?.blur());
  await page.keyboard.press("Alt+Digit3");
  await expect(page).toHaveURL(/#analysis/);
  await page.keyboard.press("Alt+Digit1");
  // A negative check: give a wrong jump the time a route change takes.
  await page.waitForTimeout(500);
  await expect(page).toHaveURL(/#analysis/);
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
  for (const segment of ["app", "equipment", "connections", "coach"]) {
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

test("@responsive the navigation shows fitting labels and no panel outline after reload", async ({ page }) => {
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
  const items = page.locator(".desktop-nav:visible .nav-item, .bottom-nav:visible .nav-item");
  await expect(items).toHaveCount(5);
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
});

test("@responsive each navigation item is a stable hash link that opens and focuses its panel", async ({ page }) => {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  await expect(page.locator("html")).toHaveAttribute("lang", "de");
  await expect(page.locator("svg.icon-sprite")).toHaveCount(1);
  for (const [name, hash, panel] of [["Kalender", "#plan/overview", "workoutsPanel"], ["Analyse", "#analysis/running", "dataPanel"], ["Mehr", "#more", "profilePanel"], ["Coach", "#coach", "chatPanel"]]) {
    const item = page.locator(`.desktop-nav:visible .nav-item[aria-label="${name}"], .bottom-nav:visible .nav-item[aria-label="${name}"]`);
    await expect(item, name).toHaveAttribute("href", hash);
    await item.click();
    await expect(page).toHaveURL(new RegExp(`${hash}$`));
    await expect(page.locator(`#${panel}`)).toHaveClass(/active/);
    await expect(page.locator(`#${panel}`)).toBeFocused();
    await expect(item).toHaveAttribute("aria-current", "page");
  }
  // A hash of a removed route opens the Coach and replaces the address.
  for (const removed of ["#today", "#activities", "#planned", "#analysis/history"]) {
    await page.goto(`/${removed}`);
    await expect(page).toHaveURL(/#coach$/);
    await expect(page.locator("#chatPanel")).toHaveClass(/active/);
  }
});

test("@responsive Alt+1 to Alt+5 switch the main views outside text fields and are listed in App", async ({ page }) => {
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  const current = page.locator(".bottom-nav .nav-item[aria-current='page'], .desktop-nav .nav-item[aria-current='page']").first();
  // Navigation order, as the nav lists them (#2812).
  for (const [digit, name, hash] of [[2, "Kalender", /#plan/], [3, "Analyse", /#analysis/], [4, "Ernährung", /#nutrition/], [5, "Mehr", /#more/], [1, "Coach", /#coach/]]) {
    await page.keyboard.press(`Alt+Digit${digit}`);
    await expect(page).toHaveURL(hash);
    await expect(current).toHaveAttribute("aria-label", name);
    await expect(page.locator(`.desktop-nav .nav-item[aria-label='${name}']`)).toHaveAttribute("aria-keyshortcuts", `Alt+${digit}`);
  }
  // Typing keeps the view; Ctrl+Alt (AltGr) types characters and switches nothing.
  await page.locator("#messageInput").focus();
  await page.keyboard.press("Alt+Digit2");
  await page.locator("#messageInput").blur();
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
  await expect(page).toHaveURL(/#coach/);
  await probe("tooltip");
  await page.keyboard.press("Alt+Digit3");
  await expect(page).toHaveURL(/#analysis/);
  await page.evaluate(async () => { document.getElementById("shortcutProbe").remove(); await AppRouter.navigate("more/app", { historyMode: "replace" }); });
  const help = page.locator(".shortcut-help");
  if ((page.viewportSize()?.width || 0) < 768) {
    await expect(help).toBeHidden();
    return;
  }
  await help.locator("summary").click();
  await expect(help.locator("dt")).toHaveText(["Alt+1", "Alt+2", "Alt+3", "Alt+4", "Alt+5"]);
  await expect(help.locator("dd")).toHaveText(["Coach", "Kalender", "Analyse", "Ernährung", "Mehr"]);
});

test("@responsive Betrieb & Diagnose lists the release changes from the image as plain text, a build without them keeps the version line", async ({ page }) => {
  const releases = [
    // The newest release without Changelog lines is left out; the last one with them opens (#4175).
    { version: null, after: "2.1.16", commits: [] },
    { version: "2.1.16", commits: [] },
    { version: "2.1.15", commits:["feat(calendar): sport filter (#2853)", "fix(sync): keeps the error", "docs(spec): <img src=x onerror=\"window.injected=1\">"] },
    { version: "2.1.14", commits: ["feat(analysis): pace zones (#2839)"] },
  ];
  let served = true;
  // The context route also answers the service worker's request after the reload.
  await page.context().route("**/changelog.json", (route) => (served ? route.fulfill({ json: { releases } }) : route.fulfill({ status: 404, body: "" })));
  await page.goto("/#more/operations");
  const changelog = page.locator(".release-changelog");
  await expect(changelog.locator(":scope > summary")).toHaveText(/^Version v\d+\.\d+\.\d+ · Änderungen$/);
  // The newest release is open; older ones are collapsed (#2899).
  await expect(changelog.locator(":scope > h4")).toHaveText(["Version 2.1.15", "Neu", "Behoben"]);
  await expect(changelog.locator(":scope > ul").first()).toHaveText("calendar: sport filter");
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
  await expect(changelog.getByText("analysis: pace zones")).toBeHidden();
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
  await page.goto("/#plan/overview");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  // The status strip is no part of this measure and may join at any moment (due equipment once the browser is idle).
  await page.evaluate(() => document.querySelector("#statusStrip").style.setProperty("display", "none", "important"));
  const heights = [];
  for (const route of ["plan/overview", "plan/library", "plan/plans", "plan/season", "more/app", "more/connections", "analysis/strength"]) {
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
