const { test, expect } = require("./helpers/today");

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
  // The click returns before the route handler has run: wait for the request, not for the click.
  await expect.poll(() => confirmed).toEqual({ id: "d1" });
  await expect(page.locator("#nutritionStatus")).toContainText("Als gegessen erfasst.");
  await expect(page.locator("#nutritionEntries .nutrition-draft")).toHaveCount(1);
  await expect(page.locator("#nutritionTotals .nutrition-draft-total")).toHaveText("Geplant: + 780 kcal");
});

// #4978: "+ Entwurf" creates a draft for today to today + 7 through the real server; the day then says in
// words where Gegessenes + Entwürfe stand against the targets. "+ Mahlzeit" stays for today and the past.
test("@responsive + Entwurf plans a meal for tomorrow and the day shows its plan against the targets", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  const add = page.getByRole("button", { name: "+ Mahlzeit", exact: true });
  const draft = page.getByRole("button", { name: "+ Entwurf", exact: true });
  await expect(add).toBeVisible();
  await expect(draft).toBeVisible();
  const product = await page.evaluate(async () => (await api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ confirmed: true, name: "Entwurf Skyr", basis_amount: 100, basis_unit: "g", kcal: 60, carbs_g: 4, protein_g: 11, fat_g: 0.2 }) })).product.id);
  await page.reload();
  await page.locator("#nutritionNext").click();
  // Tomorrow has no meals to log yet, only a plan.
  await expect(add).toBeHidden();
  await expect(draft).toBeVisible();
  await draft.click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await expect(dialog.getByRole("heading", { name: "Entwurf hinzufügen" })).toBeVisible();
  await dialog.getByLabel("Abendessen").check();
  await dialog.getByLabel("Produkt oder Lebensmittel").fill("Entwurf Skyr");
  await dialog.getByRole("button", { name: "Suchen" }).click();
  await dialog.locator(".swap-result", { hasText: "Entwurf Skyr" }).first().click();
  await dialog.getByLabel("Menge Entwurf Skyr").fill("300");
  await dialog.getByRole("button", { name: "Als Entwurf eintragen" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionStatus")).toContainText("als Abendessen (Entwurf) geplant.");
  const card = page.locator(".nutrition-card.nutrition-draft", { hasText: "Entwurf Skyr" });
  await expect(card).toContainText("Entwurf");
  await expect(card).toContainText("180 kcal");
  // The plan of the day: four tiles, each with its target and a word.
  const tiles = page.locator("#nutritionTotals .nutrition-plan-tile");
  await expect(tiles).toHaveCount(4);
  await expect(tiles.first()).toContainText("Energie");
  await expect(tiles.nth(1)).toContainText("Kohlenhydrate");
  // The tiles keep their words inside the screen at 200 % text size.
  const overflow = await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const width = document.documentElement.clientWidth;
    const found = [...document.querySelectorAll("#nutritionTotals .nutrition-plan, #nutritionTotals .nutrition-plan *")]
      .filter((element) => element.getClientRects().length)
      .filter((element) => element.getBoundingClientRect().right > width + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
    document.documentElement.style.fontSize = "";
    return found;
  });
  expect(overflow).toEqual([]);
  // A draft is never queued: the day's totals do not count it.
  await expect(page.locator("#nutritionTotals .nutrition-total")).toHaveCount(0);
  // Today to today + 7 keep the button (#4994); eight days ahead has none.
  for (let reach = 2; reach <= 7; reach += 1) await page.locator("#nutritionNext").click();
  await expect(draft).toBeVisible();
  await page.locator("#nutritionNext").click();
  await expect(draft).toBeHidden();
  // The draft and the product of this test go again.
  await page.evaluate(async (id) => {
    const { drafts } = await api(`/api/nutrition/day?date=${addDateKey(todayIso(), 1)}`);
    for (const item of drafts) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id: item.id }) });
    await api("/api/nutrition/products/archive", { method: "POST", body: JSON.stringify({ id, confirmed: true }) });
  }, product);
});

// #5003: "Auswärts essen" in the "+ Entwurf" sheet plans an estimated draft by its kcal; carbohydrate, protein
// and fat stay unknown when empty, the card says "Menge geschätzt" and the shopping list never names it.
test("@responsive an eating-out placeholder plans estimated kcal and stays off the shopping list", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.locator("#nutritionNext").click();
  await page.getByRole("button", { name: "+ Entwurf", exact: true }).click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await dialog.getByLabel("Abendessen").check();
  await dialog.getByLabel("Was").fill("Restaurant: Italiener");
  const add = dialog.getByRole("button", { name: "Auswärts eintragen" });
  // Without kcal nothing is saved.
  await add.click();
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("kcal (geschätzt)")).toBeFocused();
  await dialog.getByLabel("kcal (geschätzt)").fill("1100");
  await dialog.getByLabel("Eiweiß g").fill("45");
  // The fields keep their labels inside the sheet at 200 % text size.
  const overflow = await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const sheet = document.querySelector("#nutritionTemplateDialog form").getBoundingClientRect();
    const found = [...document.querySelectorAll(".nutrition-eat-out *")]
      .filter((element) => element.getClientRects().length)
      .filter((element) => element.getBoundingClientRect().right > sheet.right + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
    document.documentElement.style.fontSize = "";
    return found;
  });
  expect(overflow).toEqual([]);
  await add.click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionStatus")).toContainText("„Restaurant: Italiener“ als Abendessen (Entwurf) geplant.");
  const card = page.locator(".nutrition-card.nutrition-draft", { hasText: "Restaurant: Italiener" });
  await expect(card).toContainText("Menge geschätzt");
  await expect(card).toContainText("1.100 kcal");
  const read = await page.evaluate(async () => {
    const day = addDateKey(todayIso(), 1);
    const { drafts } = await api(`/api/nutrition/day?date=${day}`);
    const shopping = await api("/api/nutrition/shopping");
    for (const item of drafts) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id: item.id }) });
    const away = drafts.find((item) => item.description === "Restaurant: Italiener");
    return {
      values: [away.kcal, away.carbs_g, away.protein_g, away.fat_g, away.estimate_uncertain],
      listed: [...shopping.items, ...shopping.without_product].map((row) => row.name),
    };
  });
  expect(read.values).toEqual([1100, null, 45, null, true]);
  expect(read.listed).not.toContain("Restaurant: Italiener");
});

// #4933: "Einkaufsliste (n)" under the diary opens the products of the drafts of today to today + 7 with their
// totals and packages; a check holds while the total is unchanged and goes when more is planned.
test("@responsive the shopping list totals the drafts and a check goes when the total changes", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  const ids = await page.evaluate(async () => {
    const product = (await api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ confirmed: true, name: "Liste Skyr", basis_amount: 100, basis_unit: "g", kcal: 60, carbs_g: 4, protein_g: 11, fat_g: 0.2, package_amount: 450, package_unit: "g" }) })).product.id;
    const plan = (offset, amount) => api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: addDateKey(todayIso(), offset), meal_type: "snack", product_id: product, amount, unit: "g", planned: true }) });
    const drafts = [(await plan(0, 300)).entry.id, (await plan(1, 250)).entry.id];
    return { product, drafts };
  });
  await page.reload();
  const open = page.getByRole("button", { name: /^Einkaufsliste \(\d+\)$/ });
  await expect(open).toBeVisible();
  const mine = page.locator("#nutritionTemplateDialog .shop-row", { hasText: "Liste Skyr", hasNotText: "übrig" });
  await open.click();
  await expect(mine).toContainText("550 g · 2 Packungen (à 450 g)");
  await expect(mine).toContainText("aus 2 Mahlzeiten");
  const dialog = page.locator("#nutritionTemplateDialog");
  const before = Number((await open.textContent()).match(/\d+/)[0]);
  await mine.getByRole("checkbox").check();
  await expect(open).toHaveText(`Einkaufsliste (${before - 1})`);
  await expect(mine).toHaveClass(/is-done/);
  await dialog.getByRole("button", { name: "Schließen" }).click();
  // The mark is stored: a new read shows the row checked.
  await page.reload();
  await open.click();
  await expect(mine.getByRole("checkbox")).toBeChecked();
  // #5002: 2 packages of 450 g were bought for 550 g planned: 350 g are left over.
  const rest = dialog.locator(".shop-list .shop-row", { hasText: "Liste Skyr" }).filter({ hasText: "übrig" });
  await expect(dialog.getByRole("heading", { name: "Packungsreste" })).toBeVisible();
  await expect(rest).toContainText("350 g übrig");
  await dialog.getByRole("button", { name: "Schließen" }).click();
  // More planned: the row is open again with only the difference, and its remainder is gone.
  await page.evaluate((id) => api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: todayIso(), meal_type: "snack", product_id: id, amount: 100, unit: "g", planned: true }) }), ids.product);
  await page.reload();
  await open.click();
  await expect(mine).toContainText("noch 100 g · 1 Packung (à 450 g)");
  await expect(mine).toContainText("550 g gekauft, 650 g geplant");
  await expect(mine.getByRole("checkbox")).not.toBeChecked();
  await expect(dialog.getByRole("heading", { name: "Packungsreste" })).toBeHidden();
  // The sheet keeps its text inside the screen at 200 % text size, with the partly bought row and with a remainder.
  const overflowing = () => page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const sheet = document.querySelector("#nutritionTemplateDialog");
    const width = document.documentElement.clientWidth;
    const found = [...sheet.querySelectorAll(".shop-list, .shop-list *, .chip-field, .chip-field *")]
      .filter((element) => element.getClientRects().length)
      .filter((element) => element.getBoundingClientRect().right > width + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
    document.documentElement.style.fontSize = "";
    return found;
  });
  expect(await overflowing()).toEqual([]);
  // Checked again, the bought amount is the new total: 900 g bought for 650 g planned leave 250 g.
  await mine.getByRole("checkbox").check();
  await expect(mine).not.toContainText("gekauft");
  await expect(rest).toContainText("250 g übrig");
  expect(await overflowing()).toEqual([]);
  await dialog.getByRole("button", { name: "Schließen" }).click();
  // The drafts and the product of this test go again.
  await page.evaluate(async ({ product, drafts }) => {
    const today = await api(`/api/nutrition/day?date=${todayIso()}`);
    for (const id of [...drafts, ...today.drafts.map((item) => item.id)]) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id }) }).catch(() => {});
    await api("/api/nutrition/products/archive", { method: "POST", body: JSON.stringify({ id: product, confirmed: true }) });
  }, ids);
});

// #5002: "Bis" ends the list on a day of today to today + 7 (default today + 3); the device remembers the choice
// and the count button follows it.
test("@responsive the shopping list ends on the day chosen under Bis and the device remembers it", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  const ids = await page.evaluate(async () => {
    const make = async (name) => (await api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ confirmed: true, name, basis_amount: 100, basis_unit: "g", kcal: 60, carbs_g: 4, protein_g: 11, fat_g: 0.2 }) })).product.id;
    const plan = async (product, offset, amount) => (await api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: addDateKey(todayIso(), offset), meal_type: "snack", product_id: product, amount, unit: "g", planned: true }) })).entry.id;
    const near = await make("Bis Nah");
    const far = await make("Bis Fern");
    return { products: [near, far], drafts: [await plan(near, 0, 200), await plan(near, 5, 300), await plan(far, 5, 100)] };
  });
  await page.reload();
  const label = (days) => page.evaluate((n) => nutritionRaceDay(addDateKey(todayIso(), n), true), days);
  const open = page.getByRole("button", { name: /^Einkaufsliste \(\d+\)$/ });
  const dialog = page.locator("#nutritionTemplateDialog");
  const near = dialog.locator(".shop-row", { hasText: "Bis Nah" });
  const far = dialog.locator(".shop-row", { hasText: "Bis Fern" });
  await expect(open).toBeVisible();
  const before = Number((await open.textContent()).match(/\d+/)[0]);
  await open.click();
  // Default today + 3: the draft of today only, the chip of that day chosen.
  await expect(dialog.getByRole("radio", { name: await label(3) })).toBeChecked();
  await expect(dialog.locator(".tab-sync-detail", { hasText: "Entwürfe von heute bis" })).toContainText(await page.evaluate(() => nutritionPotDay(addDateKey(todayIso(), 3))));
  await expect(near).toContainText("200 g");
  await expect(far).toHaveCount(0);
  // Today + 5: both drafts of the product, and the second product.
  await dialog.locator(".chip", { hasText: await label(5) }).click();
  await expect(near).toContainText("500 g");
  await expect(far).toContainText("100 g");
  await expect(open).toHaveText(`Einkaufsliste (${before + 1})`);
  await dialog.getByRole("button", { name: "Schließen" }).click();
  // The choice stays across a reload, in the sheet and on the button.
  await page.reload();
  await expect(open).toHaveText(`Einkaufsliste (${before + 1})`);
  await open.click();
  await expect(dialog.getByRole("radio", { name: await label(5) })).toBeChecked();
  await expect(near).toContainText("500 g");
  // Back to the default; the drafts and products of this test go again.
  await dialog.locator(".chip", { hasText: await label(3) }).click();
  await expect(far).toHaveCount(0);
  await dialog.getByRole("button", { name: "Schließen" }).click();
  await page.evaluate(async ({ products, drafts }) => {
    for (const id of drafts) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id }) }).catch(() => {});
    for (const id of products) await api("/api/nutrition/products/archive", { method: "POST", body: JSON.stringify({ id, confirmed: true }) });
  }, ids);
});

// #4992: the sheets of "+ Mahlzeit" and "+ Entwurf" offer "Online suchen" below the own hits, with and without one.
// A plain search asks no database; only the tap does.
for (const [button, heading] of [["+ Mahlzeit", "Mahlzeit hinzufügen"], ["+ Entwurf", "Entwurf hinzufügen"]]) {
  test(`@responsive ${button} offers Online suchen below the own products, with or without a hit`, async ({ page }) => {
    const asked = [];
    const food = { id: "off:1", name: "Online Gouda", brand: "Violife", basis_amount: 100, basis_unit: "g", kcal: 300, carbs_g: 1, protein_g: 1, fat_g: 25, per_100: { kcal: 300, carbs_g: 1, protein_g: 1, fat_g: 25 }, source: "Open Food Facts" };
    const own = { id: "own-1", name: "Gouda Geschmack", brand: "Violife", basis_amount: 100, basis_unit: "g", kcal: 280, carbs_g: 2, protein_g: 1, fat_g: 24 };
    await page.route("**/api/nutrition/products/lookup", (route) => {
      const body = route.request().postDataJSON();
      asked.push(Boolean(body.online));
      return route.fulfill({ json: body.online ? { ok: true, foods: [food], local: false, failed_sources: [] } : { ok: true, foods: body.query === "Gouda" ? [own] : [], local: true } });
    });
    await page.goto("/#nutrition/diary");
    await page.getByRole("button", { name: button, exact: true }).click();
    const dialog = page.locator("#nutritionTemplateDialog");
    await expect(dialog.getByRole("heading", { name: heading })).toBeVisible();
    for (const [query, hit] of [["Gouda", true], ["Tofu", false]]) {
      await dialog.getByLabel("Produkt oder Lebensmittel").fill(query);
      await dialog.getByRole("button", { name: "Suchen", exact: true }).click();
      await expect(dialog.getByRole("heading", { name: "Deine Produkte" })).toBeVisible();
      await expect(dialog.locator(".swap-result", { hasText: "Gouda Geschmack" })).toHaveCount(hit ? 1 : 0);
      expect(asked).not.toContain(true);
      await dialog.getByRole("button", { name: "Online suchen" }).click();
      await expect(dialog.getByRole("heading", { name: "Online-Datenbanken" })).toBeVisible();
      await expect(dialog.locator(".swap-result", { hasText: "Online Gouda" })).toHaveCount(1);
      asked.length = 0;
    }
  });
}
