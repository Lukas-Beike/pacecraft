const { test, expect } = require("@playwright/test");

// Draft meals of a meal plan (#4932): between the eaten meals by time, outside the totals, "Gegessen" takes one over.
const meal = (day, id, time, description, kcal, planned) => ({
  id, meal_date: day, meal_type: "lunch", logged_at: `${day}T${time}:00`, logged_time_known: true, description, kcal,
  carbs_g: 50, protein_g: 20, fat_g: 10, source: "coach", sync_state: "local", nutrition_basis: { kind: "manual" }, planned,
});

test("@responsive a draft meal stands between the eaten meals and Gegessen takes it over", async ({ page }) => {
  let confirmed = null;
  let eaten = false;
  await page.route("**/api/nutrition/day**", async (route) => {
    const day = new URL(route.request().url()).searchParams.get("date") || await page.evaluate(() => timezoneDateKey(state.data?.profile?.timezone, new Date()));
    const breakfast = meal(day, "e1", "07:30", "Haferflocken", 520, false);
    const lunch = meal(day, "d1", "12:30", "Reis mit Hähnchen", 690, !eaten);
    const dinner = meal(day, "d2", "19:00", "Nudeln", 780, true);
    const entries = eaten ? [breakfast, lunch] : [breakfast];
    const total = entries.reduce((sum, item) => sum + item.kcal, 0);
    return route.fulfill({ json: {
      ok: true, date: day, entry_count: entries.length, entries, drafts: eaten ? [dinner] : [lunch, dinner],
      total_kcal: total, total_carbs_g: 50 * entries.length, total_protein_g: 20 * entries.length, total_fat_g: 10 * entries.length,
    } });
  });
  await page.route("**/api/nutrition/entry/confirm", (route) => {
    confirmed = route.request().postDataJSON();
    eaten = true;
    return route.fulfill({ json: { ok: true, entry: {}, change: { id: "change-1", entity_type: "nutrition_entry", action: "update", after_hash: "h" } } });
  });

  await page.goto("/#nutrition/diary");
  const cards = page.locator("#nutritionEntries .nutrition-card");
  await expect(cards).toHaveCount(3);
  await expect(cards.nth(0)).toContainText("Haferflocken");
  await expect(cards.nth(1)).toContainText("Entwurf");
  await expect(cards.nth(1)).toContainText("Reis mit Hähnchen");
  await expect(page.locator("#nutritionTotals .nutrition-draft-total")).toHaveText("Geplant: + 1.470 kcal");

  // The draft card keeps its text and "Gegessen" inside the screen at 200 % text size.
  const overflow = await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const width = document.documentElement.clientWidth;
    return [...document.querySelectorAll("#nutritionEntries .nutrition-draft, #nutritionEntries .nutrition-draft *")]
      .filter((element) => element.getClientRects().length && !(element instanceof SVGElement))
      .filter((element) => element.getBoundingClientRect().right > width + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
  });
  expect(overflow).toEqual([]);
  await page.evaluate(() => { document.documentElement.style.fontSize = ""; });

  await cards.nth(1).getByRole("button", { name: "Gegessen" }).click();
  expect(confirmed).toEqual({ id: "d1" });
  await expect(page.locator("#nutritionStatus")).toContainText("Als gegessen erfasst.");
  await expect(page.locator("#nutritionEntries .nutrition-draft")).toHaveCount(1);
  await expect(page.locator("#nutritionTotals .nutrition-draft-total")).toHaveText("Geplant: + 780 kcal");
});
