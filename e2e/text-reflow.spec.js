const { test, expect } = require("@playwright/test");

const routes = [
  ["nutrition/diary", (page) => page.locator("#nutritionTotals .nutrition-total").first()],
  ["nutrition/fuelling", (page) => page.locator("#nutritionFuelling")],
  ["nutrition/week", (page) => page.locator("#nutritionWeek .nutrition-week-chart-day").first()],
  ["nutrition/body", (page) => page.locator("#bodyAnalysisCharts [data-body-overview]")],
  ["nutrition/products", (page) => page.locator("#nutritionProductsPanel")],
];

test("@responsive the Mehr menu and banners keep their text inside at 200 % text size", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await page.waitForFunction(() => state.initialStateLoaded);
  // Banner content and measurement share one evaluate so a sync poll cannot hide a banner in between.
  const measure = () => page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const action = { href: "#more/connections", label: "Anbindungen öffnen" };
    updateStatusSources({
      offline: { level: "warning", title: "Offline", detail: "Änderungen können gerade nicht gespeichert werden.", stand: true },
      sync_error: { level: "critical", title: "Synchronisierung benötigt Aufmerksamkeit", detail: "Die Synchronisierung ist fehlgeschlagen. Prüfe die Anbindungen." },
      provider: { level: "critical", title: "Anbindung benötigt Aufmerksamkeit", detail: "2 Anbindungen benötigen manuelles Eingreifen.", action },
      intervals_key: { level: "info", title: "Intervals.icu-API-Schlüssel fehlt", action, dismiss() {} },
    });
    document.querySelector("#statusStrip").dataset.expanded = "true";
    renderStatusStrip();
    const banners = [document.querySelector("#statusStrip")];
    const sheet = document.querySelector("#moreMenuDialog");
    sheet.showModal();
    const problems = sheet.getClientRects().length ? [] : ["the Mehr menu is not shown"];
    for (const container of [sheet, ...banners]) {
      const box = container.getBoundingClientRect();
      if (!box.width) problems.push(`${container.id || container.className} not rendered`);
      if (box.left < 0 || box.right > document.documentElement.clientWidth + 1) problems.push(`${container.id || container.className} leaves the viewport`);
      for (const element of [container, ...container.querySelectorAll("*")]) {
        if (!element.getClientRects().length || element instanceof SVGElement) continue;
        // The low-screen strip cuts its one line with an ellipsis on purpose; the button opens the full text.
        if (getComputedStyle(element).textOverflow === "ellipsis") continue;
        // Inline labels report no scroll size, so their box must also stay inside the container.
        const inner = element.getBoundingClientRect();
        if (element.scrollWidth > element.clientWidth + 1 || inner.left < box.left - 1 || inner.right > box.right + 1) problems.push(`${container.id || container.className} > ${element.tagName.toLowerCase()}.${element.className} "${element.textContent.trim().slice(0, 30)}"`);
      }
    }
    sheet.close();
    return problems;
  });
  expect(await measure()).toEqual([]);
  // Phone projects also cover the 560-767 px band.
  if (page.viewportSize().width < 560) {
    await page.setViewportSize({ width: 600, height: 900 });
    expect(await measure(), "600 px").toEqual([]);
  }
});

test("@responsive pages do not scroll horizontally at 200 % text size", async ({ page, request }) => {
  test.setTimeout(180_000);
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  await page.goto("/#nutrition/diary");
  await page.waitForFunction(() => state.initialStateLoaded);
  await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  for (const [route, ready] of routes) {
    await page.evaluate((target) => AppRouter.navigate(target, { historyMode: "replace" }), route);
    await expect(ready(page), route).toBeVisible();
    if (route === "nutrition/week") await page.locator("#nutritionWeek").getByText("Tageswerte anzeigen", { exact: true }).click();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), route).toBeLessThanOrEqual(0);
  }
});

// #3935 X-01: at 200 % text on the phone no control is cut off, runs past the edge or breaks inside a word
// that would fit on its own line. The check reads boxes, not pixels, so a hidden clip is found too.
const WHOLE_SCREENS = [
  "more/app", "more/profile", "more/connections", "more/operations",
  "nutrition/products", "nutrition/diary", "nutrition/body", "nutrition/week", "nutrition/fuelling",
];

// The fixture has no race and no long session: the Verpflegung tab and the diary's pointer are measured on shaped reads (#4984).
const loadingDay = { g_per_kg: [10, 12], target_g: [700, 840], entries: 0, entries_without_carbs: 0, carbs_g: null, fiber_g: null, fat_g: null };
const RACE_WEEK = {
  ok: true, race: { date: "2027-04-25", name: "Hannover-Marathon", from_calendar: true }, weight_kg: 70,
  loading: [{ ...loadingDay, date: "2027-04-23" }, { ...loadingDay, date: "2027-04-24" }], loading_foods: [{ name: "Reis", carbs_g: 70, fiber_g: 1, carbs_per_fiber_g: 70 }],
  pre_race_meal: { g_per_kg: [1, 4], hours_before: [4, 1], target_g: [70, 280], carbs_g: null, entries: 0, entries_without_carbs: 0 },
  plan: { race_date: "2027-04-25", race_name: "Hannover-Marathon", start_time: "09:30", duration_s: 12600, target_carbs_g_per_h: null, items: [{ minute: -60, product: "Koffein-Gel", carbs_g: 25, volume_ml: 100 }, { minute: 30, product: "Gel Orange", carbs_g: 40, volume_ml: 150 }] },
  plan_g_per_h: 40, advised: { step: "high", low_g: 60, high_g: 120, established_max_g: 90 }, rehearsal: { status: "no_target", best_g_per_h: null, best_date: null, needed_g_per_h: null },
  caffeine: { steps: [{ minute: -60, product: "Koffein-Gel", mg: 100 }], total_mg: 100, unknown_steps: 0, mg_per_kg: 1.4, above_max: false,
    reference: { pre_mg_per_kg: 3, pre_minutes_before: 60, late_mg_per_kg: [1, 2], max_mg_per_kg: 6, efsa_single_mg: 200, efsa_day_mg: 400 } },
};
const fuellingSession = (id, day, tolerance) => ({ id, sport: "run", started_at_local: `2026-12-${day}T09:00:00`, duration_s: 9060, tolerance,
  advised: { step: "high", low_g: 60, high_g: 120, established_max_g: 90 }, during: { entries: 2, carbs_g_per_h: 74, ml_per_h: 480, sweat_loss_ml_per_h: 910, sodium_mg_per_h: 310 }, before: { entries: 1, carbs_g_per_kg: 1.6, minutes_before: 160 }, entries: [] });
const SESSION_FUELLING = { ok: true, weeks: 8, source: "Thomas, Erdman und Burke 2016", sessions: [fuellingSession("g1", "06", { mark: "mild", symptoms: ["stitch", "nausea"] }), fuellingSession("g2", "02", null)],
  products: [{ name: "Gel Orange", sessions: 2, max_g_per_h: 74, good: 1 }] };

// Small helpers, installed once in the page so each check below stays short.
function installReflowHelpers() {
  const panel = () => document.querySelector(".panel.active");
  const scrolls = (element) => /(auto|scroll)/.test(getComputedStyle(element).overflowX);
  const name = (element) => {
    const first = typeof element.className === "string" ? element.className.trim().split(/\s+/)[0] : "";
    return element.tagName.toLowerCase() + (element.id ? "#" + element.id : "") + (first ? "." + first : "");
  };
  const inScroll = (element) => {
    for (let node = element.parentElement; node && node !== panel(); node = node.parentElement) if (scrolls(node)) return true;
    return false;
  };
  const text = (node, length) => (node.textContent || "").trim().slice(0, length);
  globalThis.reflow = { panel, scrolls, name, inScroll, text };
}

function boxProblems() {
  const { panel, scrolls, name, inScroll, text } = globalThis.reflow;
  const viewport = document.documentElement.clientWidth;
  const hidden = (element) => !element.getClientRects().length || element instanceof SVGElement;
  // Inside a scroll box the table may be wider than the box, but no cell or button may cut its own text.
  const cutInScroll = (element) => inScroll(element) && !hidden(element) && getComputedStyle(element).overflowX !== "visible" && element.scrollWidth > element.clientWidth + 1 && !element.matches(".sr-only, pre");
  // A box clipped to nothing on purpose (the visually hidden heading and the card's spoken summary) shows no text to cut.
  const clippedToNothing = (element) => {
    const style = getComputedStyle(element);
    return style.clipPath === "inset(50%)" || /^rect\(0(px)?, ?0(px)?, ?0(px)?, ?0(px)?\)$/.test(style.clip);
  };
  // What sits inside such a box is hidden with it.
  const hiddenOnPurpose = (element) => clippedToNothing(element) || (element.parentElement ? hiddenOnPurpose(element.parentElement) : false);
  const exempt = (element) => hidden(element) || inScroll(element) || hiddenOnPurpose(element) || element.matches(".sr-only, pre, input, textarea, select, .threshold-info");
  const clipped = (element, style) => element.scrollWidth > element.clientWidth + 1 && !scrolls(element) && style.textOverflow !== "ellipsis" && style.display !== "inline";
  const clipDetail = (element, box) => {
    const edge = box.right + 1;
    const over = [...element.querySelectorAll("*")].filter((inner) => [...inner.getClientRects()].some((rect) => rect.right > edge));
    const leaves = over.filter((inner) => !over.some((other) => other !== inner && inner.contains(other))).slice(0, 3);
    const by = leaves.map((inner) => name(inner) + ' "' + text(inner, 24) + '" w=' + Math.round(inner.getBoundingClientRect().width)).join(", ");
    return name(element) + " clips " + (element.scrollWidth - element.clientWidth) + 'px (own "' + text(element, 28) + '" w=' + Math.round(box.width) + ")" + (by ? " by " + by : "");
  };
  const problemOf = (element) => {
    if (cutInScroll(element)) return name(element) + " in a scroll box clips " + (element.scrollWidth - element.clientWidth) + 'px ("' + text(element, 20) + '")';
    if (exempt(element)) return null;
    const box = element.getBoundingClientRect();
    if (!box.width) return null;
    if (box.right > viewport + 1 || box.left < -1) return name(element) + " leaves the screen (" + Math.round(box.left) + ".." + Math.round(box.right) + " of " + viewport + ")";
    return clipped(element, getComputedStyle(element)) ? clipDetail(element, box) : null;
  };
  return [...panel().querySelectorAll("*")].map(problemOf).filter(Boolean);
}

function wordProblems() {
  const { panel, name } = globalThis.reflow;
  const texts = [];
  const walker = document.createTreeWalker(panel(), NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) texts.push(node);
  const block = (node) => {
    let parent = node.parentElement;
    while (parent && getComputedStyle(parent).display.startsWith("inline")) parent = parent.parentElement;
    return parent;
  };
  const brokenIn = (node, container, match) => {
    const range = document.createRange();
    range.setStart(node, match.index);
    range.setEnd(node, match.index + match[0].length);
    const pieces = [...range.getClientRects()];
    const lines = new Set(pieces.map((piece) => Math.round(piece.top))).size;
    return lines > 1 && pieces.reduce((sum, piece) => sum + piece.width, 0) <= container.clientWidth - 2;
  };
  const inVisibleText = (node) => node.parentElement.getClientRects().length && !(node.parentElement instanceof SVGElement) && !node.parentElement.closest("pre, .sr-only");
  return texts.filter(inVisibleText).flatMap((node) => {
    const container = block(node);
    return [...node.textContent.matchAll(/[^\s\-/]{5,}/g)].filter((match) => brokenIn(node, container, match)).map((match) => '"' + match[0] + '" breaks inside the word in ' + name(container));
  });
}

async function wholeScreenProblems(page) {
  await page.evaluate(installReflowHelpers);
  const found = [...await page.evaluate(boxProblems), ...await page.evaluate(wordProblems)];
  return [...new Set(found)];
}

test("@responsive whole screens keep their controls and words intact at 200 % text size", async ({ page, request }, testInfo) => {
  test.skip(page.viewportSize().width > 480, "the phone layout is the one the text size breaks");
  test.setTimeout(240_000);
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  await page.route("**/api/nutrition/race-week", (route) => route.fulfill({ json: RACE_WEEK }));
  await page.route("**/api/nutrition/session-fuelling", (route) => route.fulfill({ json: SESSION_FUELLING }));
  await page.goto("/#nutrition/diary");
  await page.waitForFunction(() => state.initialStateLoaded);
  await page.evaluate(() => document.documentElement.style.setProperty("font-size", "200%", "important"));
  const found = {};
  // A renamed route falls back to the default view, which then gets measured instead (#4598, #4636).
  expect(await page.evaluate((list) => list.filter((route) => !Object.hasOwn(AppNavigation.routes, route)), WHOLE_SCREENS)).toEqual([]);
  for (const route of WHOLE_SCREENS) {
    await page.evaluate((target) => AppRouter.navigate(target, { historyMode: "replace" }), route);
    await page.waitForTimeout(600);
    await page.evaluate(() => document.querySelectorAll(".panel.active details:not([open])").forEach((element) => { element.open = true; }));
    await page.waitForFunction(() => !document.querySelector(".panel.active [data-state='loading']"));
    await page.waitForTimeout(400);
    const problems = await wholeScreenProblems(page);
    if (problems.length) {
      found[route] = problems;
      await page.screenshot({ path: testInfo.outputPath(`${route.replace("/", "-")}.png`), fullPage: true });
    }
  }
  await testInfo.attach("reflow", { body: JSON.stringify(found, null, 1), contentType: "application/json" });
  const lines = Object.entries(found).map(([route, problems]) => `${route}: ${problems.slice(0, 6).join("; ")}`);
  expect(lines, lines.join(" | ")).toEqual([]);
});

