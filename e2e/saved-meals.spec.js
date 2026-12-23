const { test, expect } = require("@playwright/test");

// #3952: a diary meal becomes a saved meal, is logged again for two portions and deleted with its receipt.
// The section keeps its open state while the page stays loaded, so a click opens it only when it is closed.
async function openTemplates(page) {
  const section = page.locator("#nutritionTemplates details");
  await expect(section).toBeVisible();
  if (!(await section.evaluate((node) => node.open))) await section.locator("summary").click();
  return section;
}

test("@responsive a diary meal is saved, logged again and deleted with a receipt", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.evaluate(() => api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: todayIso(), description: "Haferflocken", kcal: 400, carbs_g: 60, protein_g: 15, fat_g: 8 }) }));
  await page.reload();
  const meals = page.locator("#nutritionEntries .nutrition-card").filter({ has: page.getByRole("button", { name: /^Mahlzeit bearbeiten: / }) });
  await expect(meals.first()).toBeVisible();
  // "Als Mahlzeit speichern" is in the meal's edit dialog, not on the card (#4305).
  await expect(meals.first().getByRole("button", { name: "Als Mahlzeit speichern" })).toHaveCount(0);
  await meals.first().getByRole("button", { name: /^Mahlzeit bearbeiten: / }).click();
  await page.locator("#nutritionMealEditDialog").getByRole("button", { name: "Als Mahlzeit speichern" }).click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await dialog.getByLabel("Name").fill("Fixture Mahlzeit");
  await dialog.getByRole("button", { name: "Speichern" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionStatus")).toContainText("Mahlzeit gespeichert.");

  await page.goto("/#nutrition/products");
  const section = await openTemplates(page);
  await expect(section.locator("summary")).toContainText("Gespeicherte Mahlzeiten (1)");
  const card = section.locator("article", { hasText: "Fixture Mahlzeit" });
  await expect(card).toContainText("kcal");
  await card.getByRole("button", { name: "Eintragen" }).click();
  await dialog.getByLabel("Portionen").fill("2");
  await dialog.getByRole("button", { name: "Eintragen" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionProductStatus")).toContainText("Mahlzeit eingetragen.");

  await page.goto("/#nutrition/diary");
  await expect(page.locator(".nutrition-card", { hasText: "Fixture Mahlzeit · 2 Portionen" })).toBeVisible();

  await page.goto("/#nutrition/products");
  await openTemplates(page);
  await page.getByRole("button", { name: "Gespeicherte Mahlzeit löschen: Fixture Mahlzeit" }).click();
  await expect(page.locator("#nutritionProductStatus")).toContainText("Gespeicherte Mahlzeit gelöscht.");
  await page.locator("#nutritionProductStatus").getByRole("button", { name: "Rückgängig" }).click();
  await expect(page.locator("#nutritionTemplates summary")).toContainText("Gespeicherte Mahlzeiten (1)");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("@responsive the compose dialog asks for a food before it logs or keeps a meal", async ({ page }) => {
  await page.goto("/#nutrition/products");
  await openTemplates(page);
  await page.getByRole("button", { name: "Mahlzeit zusammenstellen" }).click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await dialog.getByLabel("Name").fill("Leer");
  await dialog.getByRole("button", { name: "Als Mahlzeit speichern" }).click();
  await expect(dialog.getByRole("status")).toContainText("Mindestens eine Zutat.");
  await dialog.getByRole("button", { name: "Abbrechen" }).click();
  await expect(dialog).toHaveCount(0);
});

test("@responsive a meal composed of a saved product is logged with the server's values", async ({ page }) => {
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.evaluate(() => api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ confirmed: true, name: "Haferflocken Fixture", basis_amount: 100, basis_unit: "g", kcal: 370, carbs_g: 60, protein_g: 13, fat_g: 7 }) }));
  await page.reload();
  await openTemplates(page);
  await page.getByRole("button", { name: "Mahlzeit zusammenstellen" }).click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await dialog.getByLabel("Name").fill("Mein Müsli");
  await dialog.getByLabel("Zutat suchen").fill("Haferflocken Fixture");
  await dialog.getByRole("button", { name: "Suchen" }).click();
  await dialog.locator(".swap-result", { hasText: "Haferflocken Fixture" }).click();
  await dialog.getByLabel("Menge Haferflocken Fixture").fill("50");
  await dialog.getByRole("button", { name: "Eintragen" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionProductStatus")).toContainText("Mahlzeit eingetragen.");
  await page.goto("/#nutrition/diary");
  await expect(page.locator(".nutrition-card", { hasText: "Mein Müsli" })).toContainText("185 kcal");
});

// #4610: a meal of a food and an estimate without a product is logged with the estimate's values and its flag.
test("@responsive an estimate is added to a composed meal and logged flagged as estimated", async ({ page }) => {
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  await openTemplates(page);
  await page.getByRole("button", { name: "Mahlzeit zusammenstellen" }).click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await dialog.getByLabel("Name").fill("Pasta Schätzung");
  await dialog.getByRole("button", { name: "Schätzung hinzufügen" }).click();
  const estimate = dialog.locator("fieldset", { hasText: "Mengen nur geschätzt" });
  await estimate.getByLabel("Name").fill("Tomatensoße (Restaurant)");
  await estimate.getByLabel("kcal").fill("180");
  await estimate.getByLabel("Kohlenhydrate (g)").fill("14");
  await estimate.getByLabel("Fett (g)").fill("11");
  await estimate.getByRole("button", { name: "Übernehmen" }).click();
  await expect(estimate).toHaveCount(0);
  const row = dialog.locator(".edit-row", { hasText: "Tomatensoße (Restaurant)" });
  await expect(row.locator(".estimate-chip")).toHaveText("Schätzung");
  await dialog.getByRole("button", { name: "Eintragen" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionProductStatus")).toContainText("Mahlzeit eingetragen.");
  await page.goto("/#nutrition/diary");
  const card = page.locator(".nutrition-card", { hasText: "Pasta Schätzung" });
  await expect(card).toContainText("180 kcal");
  await expect(card).toContainText("Menge geschätzt");
});

// #4304: "+ Mahlzeit" sits under the diary day, empty or not. Its sheet logs a searched product or database
// food with its amount, or a saved meal, as a new meal of the chosen type on the shown day.
test("@responsive + Mahlzeit logs a searched food or a saved meal on the shown day", async ({ page }) => {
  let empty = true;
  await page.route("**/api/nutrition/day**", async (route) => {
    // The test reloads: a read still in flight then needs no answer (#5095, as #3449).
    try {
      const response = await route.fetch();
      const json = await response.json();
      await route.fulfill({ response, json: empty ? { ...json, entries: [], entry_count: 0 } : json });
    } catch (error) {
      if (!/Response has been disposed|Target page, context or browser has been closed/.test(String(error))) throw error;
    }
  });
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#nutritionEmptyDay")).toHaveText("Noch keine Mahlzeiten erfasst.");
  const add = page.getByRole("button", { name: "+ Mahlzeit", exact: true });
  await expect(add).toBeVisible();
  empty = false;
  const ids = await page.evaluate(async () => {
    const product = await api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ confirmed: true, name: "Skyr Fixture", basis_amount: 100, basis_unit: "g", kcal: 60, carbs_g: 4, protein_g: 11, fat_g: 0.2 }) });
    const entry = await api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: todayIso(), description: "Porridge Fixture", kcal: 350, carbs_g: 55, protein_g: 12, fat_g: 7 }) });
    const template = await api("/api/nutrition/templates/from-entry", { method: "POST", body: JSON.stringify({ id: (entry.entry || entry).id, name: "Porridge gespeichert" }) });
    return { product: (product.product || product).id, template: (template.template || template).id };
  });
  // #4951: the own products answer a plain search from the server; a database food comes with "Online suchen",
  // answered here (the fixture asks no provider).
  await page.route("**/api/nutrition/products/lookup", async (route) => {
    if (!route.request().postDataJSON().online) { await route.fallback(); return; }
    await route.fulfill({ json: { ok: true, local: false, failed_sources: [], foods: [{ id: "bls:H861000", name: "Tofu", source: "BLS 4.0", basis_amount: 100, basis_unit: "g", per_100: { kcal: 115, carbs_g: 1, protein_g: 12, fat_g: 7 } }] } });
  });
  await page.reload();
  await expect(page.locator(".nutrition-card", { hasText: "Porridge Fixture" })).toBeVisible();
  await expect(add).toBeVisible();

  const dialog = page.locator("#nutritionTemplateDialog");
  for (const [query, name, amount, online] of [["Skyr Fixture", "Skyr Fixture", "200", false], ["Tofu", "Tofu", "150", true]]) {
    await add.click();
    await expect(dialog.getByRole("heading", { name: "Mahlzeit hinzufügen" })).toBeVisible();
    await dialog.getByLabel("Abendessen").check();
    await dialog.getByLabel("Produkt oder Lebensmittel").fill(query);
    await dialog.getByRole("button", { name: "Suchen" }).click();
    if (online) await dialog.getByRole("button", { name: "Online suchen" }).click();
    await dialog.locator(".swap-result", { hasText: name }).first().click();
    await expect(dialog.getByLabel(`Menge ${name}`)).toBeFocused();
    await dialog.getByLabel(`Menge ${name}`).fill(amount);
    await dialog.getByRole("button", { name: "Eintragen" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page.locator("#nutritionStatus")).toContainText(`„${name}“ als Abendessen erfasst.`);
    await expect(page.locator(".nutrition-card", { hasText: name })).toContainText("Abendessen");
  }

  await add.click();
  await dialog.getByRole("button", { name: "Porridge gespeichert" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionStatus")).toContainText("„Porridge gespeichert“ eingetragen.");
  // Logged under the saved meal's own description, next to the meal it was made from.
  await expect(page.locator(".nutrition-card", { hasText: "Porridge Fixture" })).toHaveCount(2);
  // The saved meal and product of this test go again.
  await page.evaluate(({ template, product }) => Promise.all([
    api("/api/nutrition/templates/delete", { method: "POST", body: JSON.stringify({ id: template, confirmed: true }) }),
    api("/api/nutrition/products/archive", { method: "POST", body: JSON.stringify({ id: product, confirmed: true }) }),
  ]), ids);
});

// #4916: a batch recipe is composed with the weighed cooked weight of the whole pot, saved as a pot (no direct
// "Eintragen"), shown per 100 g, and logged by the cooked grams eaten, from the list and from "+ Mahlzeit".
test("@responsive a pot is composed with its cooked weight and logged by grams", async ({ page }) => {
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  const product = await page.evaluate(async () => (await api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ confirmed: true, name: "Reis Fixture", basis_amount: 100, basis_unit: "g", kcal: 350, carbs_g: 78, protein_g: 7, fat_g: 1 }) })).product.id);
  await page.reload();
  const section = await openTemplates(page);
  await page.getByRole("button", { name: "Mahlzeit zusammenstellen" }).click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await dialog.getByLabel("Name").fill("Reis-Topf");
  await dialog.getByLabel("Zutat suchen").fill("Reis Fixture");
  await dialog.getByRole("button", { name: "Suchen" }).click();
  await dialog.locator(".swap-result", { hasText: "Reis Fixture" }).click();
  await dialog.getByLabel("Menge Reis Fixture").fill("500");
  await expect(dialog.getByRole("button", { name: "Eintragen" })).toBeVisible();
  await dialog.getByLabel("Gekocht gewogen, ganzer Topf (g)").fill("1000");
  await expect(dialog.getByRole("button", { name: "Eintragen" })).toBeHidden();
  await dialog.getByRole("button", { name: "Als Topf speichern" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionProductStatus")).toContainText("Mahlzeit gespeichert.");

  const card = section.locator("article", { hasText: "Reis-Topf" });
  await expect(card).toContainText("Topf · 1.000 g gekocht · 1.750 kcal");
  await expect(card).toContainText("pro 100 g: 175 kcal · KH 39 g · Protein 3,5 g · Fett 0,5 g");
  await card.getByRole("button", { name: "Eintragen" }).click();
  await expect(dialog.getByLabel("Portionen")).toHaveCount(0);
  const grams = dialog.getByLabel("Menge (g)");
  const half = dialog.locator(".chip", { hasText: "½ · 500 g" });
  await expect(dialog.locator(".chip")).toHaveText(["¼ · 250 g", "⅓ · 333 g", "½ · 500 g", "Alles · 1.000 g"]);
  await half.click();
  await expect(grams).toHaveValue("500");
  await expect(dialog.getByText("875 kcal · KH 195 g · Protein 17,5 g · Fett 2,5 g")).toBeVisible();
  await grams.fill("200");
  await expect(half.locator("input")).not.toBeChecked();
  await expect(dialog.getByText("350 kcal · KH 78 g · Protein 7 g · Fett 1 g")).toBeVisible();
  await dialog.getByRole("button", { name: "Eintragen" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionProductStatus")).toContainText("Mahlzeit eingetragen.");
  await page.goto("/#nutrition/diary");
  await expect(page.locator(".nutrition-card", { hasText: "Reis-Topf · 200 g von 1000 g" })).toContainText("350 kcal");

  // The one-tap list of "+ Mahlzeit" asks for the grams instead of logging the whole pot.
  await page.getByRole("button", { name: "+ Mahlzeit", exact: true }).click();
  await dialog.getByRole("button", { name: "Reis-Topf" }).click();
  await expect(dialog.getByRole("heading", { name: "Reis-Topf" })).toBeVisible();
  await expect(dialog.getByLabel("Menge (g)")).toBeVisible();
  await dialog.getByRole("button", { name: "Abbrechen" }).click();
  await expect(dialog).toHaveCount(0);

  await page.goto("/#nutrition/products");
  await openTemplates(page);
  await page.getByRole("button", { name: "Gespeicherte Mahlzeit bearbeiten: Reis-Topf" }).click();
  await expect(dialog.getByLabel("Gekocht gewogen, ganzer Topf (g)")).toHaveValue("1000");
  await dialog.getByRole("button", { name: "Abbrechen" }).click();
  await page.getByRole("button", { name: "Gespeicherte Mahlzeit löschen: Reis-Topf" }).click();
  await expect(page.locator("#nutritionProductStatus")).toContainText("Gespeicherte Mahlzeit gelöscht.");
  await page.evaluate((id) => api("/api/nutrition/products/archive", { method: "POST", body: JSON.stringify({ id, confirmed: true }) }), product);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

// #5000: "Heute gekocht" stores today as the pot's cook day; the dialog's line then names what is left, what is
// planned and the last day it keeps, and every logged portion lowers the rest.
test("@responsive a pot is cooked today, names its rest and the rest drops with a logged portion", async ({ page }) => {
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  const pot = await page.evaluate(async () => {
    const saved = await api("/api/nutrition/templates", { method: "POST", body: JSON.stringify({ name: "Rest-Topf Fixture", description: "Bohnen und Reis", kcal: 2400, carbs_g: 300, protein_g: 100, fat_g: 60, cooked_weight_g: 2400 }) });
    return (saved.template || saved).id;
  });
  await page.reload();
  const section = await openTemplates(page);
  const card = section.locator("article", { hasText: "Rest-Topf Fixture" });
  const dialog = page.locator("#nutritionTemplateDialog");
  const line = dialog.locator("p.tab-sync-detail").first();
  const rest = (left, planned = "") => new RegExp(`^Rest ${left} g von 2\\.300 g${planned} · haltbar bis \\p{L}{2}\\. \\d{2}\\.\\d{2}\\.$`, "u");

  await card.getByRole("button", { name: "Eintragen" }).click();
  await expect(line).toHaveText("Kein Kochtag eingetragen.");
  await expect(dialog.getByLabel("Gekocht (g)")).toHaveValue("2400");
  // This cook weighed less than the saved pot.
  await dialog.getByLabel("Gekocht (g)").fill("2300");
  const cooked = page.waitForResponse((response) => response.url().endsWith("/api/nutrition/pot-cook") && response.request().method() === "POST");
  await dialog.getByRole("button", { name: "Heute gekocht" }).click();
  const change = (await (await cooked).json()).change;
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionProductStatus")).toContainText("Topf als gekocht eingetragen.");
  await expect(page.locator("#nutritionProductStatus").getByRole("button", { name: "Rückgängig" })).toBeVisible();

  await card.getByRole("button", { name: "Eintragen" }).click();
  await expect(line).toHaveText(rest("2\\.300"));
  await dialog.getByLabel("Menge (g)").fill("350");
  await dialog.getByRole("button", { name: "Eintragen" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionProductStatus")).toContainText("Mahlzeit eingetragen.");
  // A chip is a share of this cook's weight: a quarter of 2300 g, not of the saved 2400 g.
  await card.getByRole("button", { name: "Eintragen" }).click();
  await expect(line).toHaveText(rest("1\\.950"));
  // The chips name the grams of this cook, which the rest then loses.
  await expect(dialog.locator(".chip")).toHaveText(["¼ · 575 g", "⅓ · 767 g", "½ · 1.150 g", "Alles · 2.300 g"]);
  await dialog.locator(".chip", { hasText: "¼" }).click();
  await dialog.getByRole("button", { name: "Eintragen" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionProductStatus")).toContainText("Mahlzeit eingetragen.");

  // A draft of the pot is planned apart and does not lower the rest.
  await page.evaluate((id) => api("/api/nutrition/templates/log", { method: "POST", body: JSON.stringify({ id, cooked_g: 450, planned: true }) }), pot);
  await card.getByRole("button", { name: "Eintragen" }).click();
  await expect(line).toHaveText(rest("1\\.375", " · verplant 450 g"));

  // The line and the row keep their text inside the screen at 200 % text size.
  const overflow = await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const form = document.querySelector("#nutritionTemplateDialog form");
    const width = document.documentElement.clientWidth;
    const found = [form.querySelector("p.tab-sync-detail"), ...form.querySelectorAll(".edit-controls, .edit-controls *")]
      .filter((element) => element.getClientRects().length)
      .filter((element) => element.getBoundingClientRect().right > width + 1 || (element.tagName !== "INPUT" && element.scrollWidth > element.clientWidth + 1))
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
    document.documentElement.style.fontSize = "";
    return found;
  });
  expect(overflow).toEqual([]);
  await dialog.getByRole("button", { name: "Abbrechen" }).click();

  // The data of this test goes again: its entries, the cook through its undo, the saved meal.
  await page.evaluate(async ({ id, hash, changeId }) => {
    const { entries, drafts } = await api(`/api/nutrition/day?date=${todayIso()}`);
    for (const item of [...entries, ...drafts].filter((entry) => entry.description.startsWith("Rest-Topf Fixture"))) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id: item.id }) });
    await api("/api/change-history/undo", { method: "POST", body: JSON.stringify({ change_id: changeId, expected_current_hash: hash }) });
    await api("/api/nutrition/templates/delete", { method: "POST", body: JSON.stringify({ id, confirmed: true }) });
  }, { id: pot, hash: change.after_hash, changeId: change.id });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
