const { test, expect } = require("@playwright/test");
const { waitForSettledState } = require("./helpers/settled-state");

// The routes below miss requests that pass through the service worker's fetch listener (#3842).
test.use({ serviceWorkers: "block" });

const review = (weeks, changes = {}) => ({
  method: "block-review-v1", start: "2026-09-07", end: "2026-11-01", effective_end: "2026-11-01", weeks,
  plan_available: true, last_test: "2026-10-12",
  thresholds: { run: { lt1_hr: { start: 142, end: 145, changed_on: "2026-10-20" }, lt2_hr: { start: 168, end: 171, changed_on: "2026-10-12" }, lt2_pace: { start: 260, end: 256, changed_on: "2026-10-26" } }, ride: { lt1_hr: { start: null, end: null, changed_on: null }, lt2_hr: { start: 165, end: 165, changed_on: null }, ftp: { start: 250, end: 255, changed_on: null } } },
  compliance: { planned: 12, completed: 9, missed: 3 },
  volume: {
    run: { completed_sessions: 20, completed_duration_s: 72000 },
    ride: { completed_sessions: 10, completed_duration_s: 36000 },
    strength: { completed_sessions: 4, completed_duration_s: null },
    other: { completed_sessions: 0, completed_duration_s: null },
  },
  load: { value: 1240, measured_sessions: 30, total_sessions: 34 },
  performance: { mean_max_power: { ride: { outdoor: { durations: [{ duration_seconds: 300, earlier_watts: 250, later_watts: 260, change_watts: 10 }, { duration_seconds: 1200, earlier_watts: 230, later_watts: 225, change_watts: -5 }] } } } },
  ...changes,
});

async function openBlockReview(page, answer) {
  const requested = [];
  await page.route("**/api/analysis/block-review*", (route) => {
    const window = new URL(route.request().url()).searchParams.get("window");
    requested.push(window);
    return route.fulfill(answer(window));
  });
  await page.goto("/#analysis/load");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => state.loadedAreas.has("performance") && !state.loadPromise);
  await waitForSettledState(page);
  return requested;
}

test("@responsive Rückblick shows the block facts and reads the chosen period", async ({ page }) => {
  const weeks = { 4: 4, 8: 8, 12: 12, test: 4 };
  const requested = await openBlockReview(page, (window) => ({ json: review(weeks[window]) }));
  const card = page.locator("#blockReview");
  await expect(card.getByRole("heading", { name: "Rückblick" })).toBeVisible();
  // 8 Wochen is the default; the tiles read the one review.
  await expect(card.getByRole("button", { name: "8 Wochen" })).toHaveAttribute("aria-pressed", "true");
  await expect(card.getByRole("group", { name: "Zeitraum für Rückblick" })).toBeVisible();
  const tile = (label) => card.locator("dl > div").filter({ has: page.getByText(label, { exact: true }) });
  await expect(tile("Umfang")).toContainText("30 h");
  await expect(tile("Umfang")).toContainText("34 Einheiten");
  await expect(tile("Last")).toContainText("1.240");
  await expect(tile("Last")).toContainText("30 von 34 Einheiten mit Last");
  await expect(tile("Plan")).toContainText("9 von 12");
  await expect(tile("Bestwerte")).toContainText("1 von 2 besser");
  // #4674, as the approved card: the LT2 heart rate's change within the block and its day.
  await expect(tile("Schwellen")).toContainText("LT2 +3 bpm");
  await expect(tile("Schwellen")).toContainText("seit 12.10.2026");
  await card.getByRole("button", { name: "12 Wochen" }).click();
  await expect.poll(() => requested.at(-1)).toBe("12");
  await expect(card.getByRole("button", { name: "12 Wochen" })).toHaveAttribute("aria-pressed", "true");
  await card.getByRole("button", { name: "Seit Test" }).click();
  await expect.poll(() => requested.at(-1)).toBe("test");
  await expect(card.getByRole("button", { name: "Seit Test" })).toHaveAttribute("aria-pressed", "true");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("@responsive Rückblick shows an unknown fact as a dash", async ({ page }) => {
  await openBlockReview(page, () => ({ json: review(8, {
    plan_available: false, last_test: null, thresholds: null, compliance: { planned: 0, completed: 0, missed: 0 },
    load: { value: null, measured_sessions: 0, total_sessions: 0 }, volume: {}, performance: { not_covered: ["pace_at_heart_rate"] },
  }) }));
  const card = page.locator("#blockReview");
  for (const label of ["Umfang", "Last", "Plan", "Bestwerte", "Schwellen"]) {
    await expect(card.locator("dl > div").filter({ has: page.getByText(label, { exact: true }) }).locator("dd").first()).toHaveText("–");
  }
});

test("@responsive Rückblick names a failed read and tries again", async ({ page }) => {
  let failing = true;
  await openBlockReview(page, () => (failing ? { status: 503, json: { error: "Die Blockauswertung ist nicht verfügbar." } } : { json: review(8) }));
  const card = page.locator("#blockReview");
  await expect(card).toContainText("Die Blockauswertung ist nicht verfügbar.");
  // A background re-read while the read still fails keeps the error; only the retry itself may succeed.
  const retry = card.getByRole("button", { name: /Erneut/ });
  await expect(retry).toBeVisible();
  failing = false;
  await retry.click();
  await expect(card.locator("dl")).toBeVisible();
});

test("Rückblick belongs to Belastung only", async ({ page }) => {
  await openBlockReview(page, () => ({ json: review(8) }));
  await expect(page.locator("#blockReview")).toBeVisible();
  await page.goto("/#analysis/recovery");
  await expect(page.locator("#blockReview")).toBeHidden();
});
