const { test, expect } = require("@playwright/test");
const { waitForSettledState } = require("./helpers/settled-state");

// Analyse › Kraft: weekly hard sets per region (#4589, M15), served here as literal weeks.
test.use({ serviceWorkers: "block" });

const WEEK_STARTS = ["2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"];
const MAPPING = { legs: ["squat"], push: ["bench_press"], pull: ["row"], core: ["plank"], warmup_excluded: ["warm_up"] };

const week = (week_start, done, planned) => ({ week_start, done, planned, warmup_sets: 0, unmapped: ["carry"] });
const sets = (legs) => ({
  weeks: WEEK_STARTS.map((start, index) => week(
    start,
    { legs: index === 3 ? legs : 12, push: 8, pull: 6, core: 4, other: 2 },
    { legs: 12, push: 8, pull: 9, core: 6, other: 0 },
  )),
  mapping: MAPPING,
});

async function openKraft(page, hardSets) {
  await page.route("**/api/analysis/strength*", (route) => route.fulfill({ json: {
    start: "2026-11-09", end: "2026-11-30",
    weeks: WEEK_STARTS.map((week_start) => ({ week_start, sessions: 2, upper: 2, legs: 1, unknown: 0 })),
    hard_sets: hardSets,
  } }));
  await page.goto("/#analysis/strength");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => state.loadedAreas.has("performance") && !state.loadPromise);
  await waitForSettledState(page);
  await expect(page.locator("#strengthAnalysis").getByRole("heading", { name: "Oberkörper" })).toBeVisible();
  return page.locator("#strengthAnalysis [data-hard-sets]");
}

test("@responsive Kraft shows the hard sets per region with the last four weeks and a collapsed mapping", async ({ page }) => {
  const card = await openKraft(page, sets(9));
  await expect(card.getByRole("heading", { name: /^Harte Sätze pro Woche/ })).toBeVisible();
  await expect(card.locator("[data-region]")).toHaveCount(5);
  const legs = card.locator('[data-region="legs"]');
  await expect(legs).toContainText("9 / 12");
  await expect(legs.locator("progress")).toHaveAttribute("value", "9");
  await expect(legs.locator(".hs-t")).toHaveText(["12", "12", "12", "9"]);
  await expect(legs.locator(".hs-cur.hs-miss")).toHaveText("9");
  // A reached plan has no missed weeks; Sonstige shows its number without a plan or a bar.
  await expect(card.locator('[data-region="push"] .hs-miss')).toHaveCount(0);
  await expect(card.locator('[data-region="other"]')).toContainText("2");
  await expect(card.locator('[data-region="other"] progress, [data-region="other"] .hs-miss')).toHaveCount(0);
  const mapping = card.locator("details.hs-map");
  await expect(mapping).not.toHaveAttribute("open", "");
  await mapping.locator("summary").click();
  await expect(mapping.getByRole("row", { name: "Kniebeuge Beine" })).toBeVisible();
  await expect(mapping.getByRole("row", { name: "Tragen Sonstige" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("@responsive Kraft without hard sets and without a plan shows no hard sets card", async ({ page }) => {
  const empty = { legs: 0, push: 0, pull: 0, core: 0, other: 0 };
  const card = await openKraft(page, { weeks: WEEK_STARTS.map((start) => week(start, empty, empty)), mapping: MAPPING });
  await expect(card).toHaveCount(0);
});
