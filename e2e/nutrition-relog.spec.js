const { test, expect } = require("@playwright/test");
const AxeBuilder = require("@axe-core/playwright").default;

// #4915: the diary offers its most frequent meals of the meal type "+ Mahlzeit" preselects, and the
// day before; one tap logs the stored meal on the shown day, with a receipt, or waits in the outbox.
test.use({ serviceWorkers: "block" });

const NAME = "Relog Gericht";
const RELOG = "**/api/nutrition/entry/relog";

async function seed(page) {
  await page.goto("/#nutrition/diary");
  await expect.poll(() => page.evaluate(() => Boolean(state.data) && state.loadPromise === null)).toBe(true);
  await page.evaluate(async (name) => {
    const day = (back) => timezoneDateKey(state.data?.profile?.timezone, new Date(Date.now() - back * 86_400_000));
    for (const back of [1, 2]) {
      for (const meal_type of ["breakfast", "lunch", "dinner", "snack"]) {
        await api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: day(back), meal_type, description: name, kcal: 400, carbs_g: 50, protein_g: 20, fat_g: 10, source: "manual" }) });
      }
    }
  }, NAME);
  await page.reload();
}

async function cleanup(page) {
  await page.evaluate(async (name) => {
    for (const back of [0, 1, 2]) {
      const day = timezoneDateKey(state.data?.profile?.timezone, new Date(Date.now() - back * 86_400_000));
      const read = await api(`/api/nutrition/day?date=${day}`);
      for (const entry of read.entries.filter((item) => item.description === name)) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id: entry.id }) });
    }
  }, NAME);
}

test("@responsive one tap logs a frequent meal on the shown day and its receipt takes it back", async ({ page }) => {
  await page.setViewportSize({ width: page.viewportSize().width, height: 800 });
  await seed(page);
  const strip = page.locator("#nutritionRelog");
  const chip = strip.getByRole("button", { name: new RegExp(`${NAME}.*400 kcal`) });
  await expect(chip).toBeVisible();
  await expect(strip.getByRole("button", { name: /von gestern$/ })).toBeVisible();
  expect(await new AxeBuilder({ page }).include("#nutritionRelog").withTags(["wcag2aa"]).analyze()).toEqual(expect.objectContaining({ violations: [] }));
  const cards = page.locator("#nutritionEntries .nutrition-card").filter({ hasText: NAME });
  await expect(cards).toHaveCount(0);
  await chip.click();
  await expect(page.locator("#nutritionStatus")).toContainText(`„${NAME}“ eingetragen.`);
  await expect(cards).toHaveCount(1);
  await expect(strip.getByRole("button", { name: new RegExp(NAME) }).first()).toBeVisible();
  await page.locator("#nutritionStatus").getByRole("button", { name: "Rückgängig" }).click();
  await expect(cards).toHaveCount(0);
  // The meals of the day before come over together and are taken back together.
  await strip.getByRole("button", { name: /von gestern$/ }).click();
  await expect(page.locator("#nutritionStatus")).toContainText("eingetragen.");
  await expect(cards).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
  await cleanup(page);
});

test("@responsive a meal relogged offline is sent once after reconnecting", async ({ page }) => {
  await page.setViewportSize({ width: page.viewportSize().width, height: 800 });
  await seed(page);
  const sent = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/nutrition/entry/relog") sent.push(request.headers()["idempotency-key"]);
  });
  await page.context().route(RELOG, (route) => route.abort("internetdisconnected"));
  await page.locator("#nutritionRelog").getByRole("button", { name: new RegExp(`${NAME}.*400 kcal`) }).click();
  await expect(page.locator("#nutritionStatus")).toContainText("wartet, noch nicht gesendet");
  await expect(page.locator("#statusStrip")).toContainText("1 Eintrag wartet");
  await page.context().unroute(RELOG);
  await page.evaluate(() => globalThis.dispatchEvent(new Event("online")));
  await expect(page.locator("#statusStrip")).not.toContainText("wartet");
  await expect.poll(() => sent.length).toBe(2);
  expect(sent[1]).toBe(sent[0]);
  await page.reload();
  await expect(page.locator("#nutritionEntries .nutrition-card").filter({ hasText: NAME })).toHaveCount(1);
  await cleanup(page);
});
