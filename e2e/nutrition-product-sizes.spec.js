const { test, expect } = require("@playwright/test");

// #4440: portion and package size can be entered at every entry point that opens the editable product form.
test.use({ serviceWorkers: "block" });

const OWN = { id: "own-sizes", name: "Eigenes Müsli", brand: "Fixture", barcode: null, origin: "own", source: "manual", basis_amount: 100, basis_unit: "g", kcal: 380, carbs_g: 60, protein_g: 10, fat_g: 8, sugar_g: null, fiber_g: null, salt_g: null, favorite: 0, status: "active", filled_fields: {} };
const HIT = { id: "off:4006381333931", name: "Haferdrink", brand: "Beispiel", barcode: "4006381333931", source: "open_food_facts", basis_amount: 100, basis_unit: "ml", per_100: { kcal: 46, carbs_g: 6.7, protein_g: 1, fat_g: 1.5 } };

async function withProducts(page, products = []) {
  const requests = [];
  await page.route("**/api/nutrition/products**", async (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    if (request.method() === "GET") return route.fulfill({ json: { ok: true, products } });
    if (pathname.endsWith("/lookup")) return route.fulfill({ json: { ok: true, foods: [HIT], local: false, source: "open_food_facts" } });
    const body = request.postDataJSON();
    requests.push({ method: request.method(), body });
    return route.fulfill({ json: { ok: true, product: { ...OWN, ...body, id: body.id || "own-new" } } });
  });
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  return requests;
}

async function enterSizes(editor) {
  await expect(editor.locator('[name="basis_unit"]')).toBeEnabled();
  await expect(editor.getByLabel(/^Portion \(/)).toBeVisible();
  await expect(editor.getByLabel(/^Packung \(/)).toBeVisible();
  await editor.locator('[name="portion_amount"]').fill("40");
  await editor.locator('[name="package_amount"]').fill("500");
}

test("@responsive Produkt anlegen takes portion and package size with the Coach off", async ({ page }) => {
  const requests = await withProducts(page);
  await page.locator("#nutritionProductManual").click();
  const editor = page.locator("#nutritionExtraction");
  await editor.locator('[name="name"]').fill("Neues Müsli");
  await editor.locator('[name="kcal"]').fill("380");
  await enterSizes(editor);
  // Each size takes a full line below the unit (#4440).
  const lines = await editor.evaluate((form) => {
    const box = (selector) => form.querySelector(selector).getBoundingClientRect();
    const grid = box(".nutrition-product-grid");
    const unit = box('[name="basis_unit"]');
    return ["portion", "package"].map((size) => { const label = box(`[data-product-size="${size}"]`); return { full: Math.abs(label.width - grid.width) <= 1, below: label.top >= unit.bottom }; });
  });
  expect(lines).toEqual([{ full: true, below: true }, { full: true, below: true }]);
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toMatchObject({ method: "POST", body: { portion_amount: 40, package_amount: 500, basis_unit: "g" } });
});

test("@responsive an own product keeps editable sizes with the Coach off", async ({ page }) => {
  const requests = await withProducts(page, [{ ...OWN, portion_amount: 30, package_amount: 750 }]);
  await page.locator("#nutritionProducts details[data-section=\"all\"] summary").click();
  await page.getByRole("button", { name: /Produkt bearbeiten: Eigenes Müsli/ }).click();
  const editor = page.locator("#nutritionExtraction");
  await expect(editor.locator('[name="portion_amount"]')).toHaveValue("30");
  await enterSizes(editor);
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toMatchObject({ method: "PUT", body: { id: "own-sizes", portion_amount: 40, package_amount: 500 } });
});

test("@responsive a database product shows Open Food Facts' sizes and takes the athlete's own", async ({ page }) => {
  const stored = { ...OWN, id: HIT.id, name: "Haferdrink", origin: "open_food_facts", source: "open_food_facts", barcode: HIT.barcode, basis_unit: "ml", fetched_at: "2026-11-20", portion_amount: 250, portion_unit: "ml", package_amount: 1000, package_unit: "ml" };
  const requests = await withProducts(page, [stored]);
  await page.locator("#nutritionProducts details[data-section=\"all\"] summary").click();
  await page.getByRole("button", { name: /Produkt bearbeiten: Haferdrink/ }).click();
  const editor = page.locator("#nutritionExtraction");
  // Name, EAN and basis stay the database's; the prefilled sizes stay editable (#4440).
  await expect(editor.locator('[name="name"]')).toBeDisabled();
  await expect(editor.locator('[name="basis_unit"]')).toBeDisabled();
  await expect(editor.getByLabel("Portion (ml)")).toHaveValue("250");
  await expect(editor.getByLabel("Packung (ml)")).toHaveValue("1000");
  await editor.locator('[name="portion_amount"]').fill("200");
  await editor.locator('[name="package_amount"]').fill("");
  await editor.getByRole("button", { name: "Nährwerte speichern" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toMatchObject({ method: "PUT", body: { id: HIT.id, portion_amount: 200, portion_unit: "ml", package_amount: null, package_unit: null } });
  expect(requests[0].body).not.toHaveProperty("name");
});

test("@responsive a barcode hit saved locally takes portion and package size with the Coach off", async ({ page }) => {
  const requests = await withProducts(page);
  await page.evaluate(() => lookupNutritionProduct("4006381333931"));
  const editor = page.locator("#nutritionExtraction");
  await expect(editor).toBeVisible();
  await expect(editor.locator('[name="name"]')).toHaveValue("Haferdrink");
  await enterSizes(editor);
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toMatchObject({ method: "POST", body: { portion_amount: 40, package_amount: 500, basis_unit: "ml" } });
});

test("@responsive a search hit saved locally takes portion and package size with the Coach off", async ({ page }) => {
  const requests = await withProducts(page);
  await page.evaluate((hit) => renderNutritionProducts([{ ...hit, local: false }], { local: false, targetId: "#nutritionLookupResult" }), HIT);
  await page.evaluate(() => { document.querySelector("#nutritionLookupResult").hidden = false; });
  await page.locator("#nutritionLookupResult").getByRole("button", { name: "Lokal speichern" }).click();
  const editor = page.locator("#nutritionExtraction");
  await expect(editor).toBeVisible();
  await enterSizes(editor);
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toMatchObject({ method: "POST", body: { portion_amount: 40, package_amount: 500, basis_unit: "ml" } });
});

test("@responsive a product without a unit shows the sizes, keeps them for the first unit and drops them when the unit changes", async ({ page }) => {
  const requests = await withProducts(page);
  // A photo reading without a basis opens with no unit chosen (#4440).
  await page.evaluate(() => saveNutritionProduct({ source: "packaging_label", name: "Fotoprodukt", kcal: 100 }));
  const editor = page.locator("#nutritionExtraction");
  await expect(editor.locator('[name="basis_unit"]')).toHaveValue("");
  await expect(editor.getByLabel("Portion (g/ml)")).toBeVisible();
  await expect(editor.getByLabel("Packung (g/ml)")).toBeVisible();
  await editor.locator('[name="portion_amount"]').fill("40");
  await editor.locator('[name="package_amount"]').fill("500");
  await editor.locator('[name="basis_unit"]').selectOption("g");
  await expect(editor.locator('[name="portion_amount"]')).toHaveValue("40");
  await expect(editor.locator('[name="package_amount"]')).toHaveValue("500");
  await expect(editor.getByLabel("Portion (g)")).toBeVisible();
  // Another unit changes what the number means: both go; a unit per portion takes no size.
  await editor.locator('[name="basis_unit"]').selectOption("ml");
  await expect(editor.locator('[name="portion_amount"]')).toHaveValue("");
  await expect(editor.locator('[name="package_amount"]')).toHaveValue("");
  await editor.locator('[name="basis_unit"]').selectOption("portion");
  await expect(editor.locator('[data-product-size]:visible')).toHaveCount(0);
  await editor.locator('[name="basis_unit"]').selectOption("g");
  await editor.locator('[name="package_amount"]').fill("500");
  await editor.locator('[name="basis_amount"]').fill("100");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0].body).toMatchObject({ basis_unit: "g", package_amount: 500, portion_amount: null });
});

// #4930: the label's caffeine per basis belongs to an own product; a database product has no such field.
test("@responsive an own product takes the caffeine in mg, empty is unknown, and a database product shows no field", async ({ page }) => {
  const stored = { ...OWN, id: HIT.id, name: "Haferdrink", origin: "open_food_facts", source: "open_food_facts", barcode: HIT.barcode, basis_unit: "ml", fetched_at: "2026-11-20" };
  const requests = await withProducts(page, [{ ...OWN, caffeine_mg: 32.5 }, stored]);
  await page.locator("#nutritionProducts details[data-section=\"all\"] summary").click();
  await page.getByRole("button", { name: /Produkt bearbeiten: Eigenes Müsli/ }).click();
  const editor = page.locator("#nutritionExtraction");
  await expect(editor.getByLabel("Koffein (mg)")).toHaveValue("32.5");
  await editor.getByLabel("Koffein (mg)").fill("");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toMatchObject({ method: "PUT", body: { id: "own-sizes", caffeine_mg: null } });
  await page.getByRole("button", { name: /Produkt bearbeiten: Haferdrink/ }).click();
  await expect(editor.locator('[name="name"]')).toBeDisabled();
  await expect(editor.getByLabel("Koffein (mg)")).toBeHidden();
});

test("@responsive a size typed before a unit per portion is chosen is dropped, so it cannot block the save unseen", async ({ page }) => {
  const requests = await withProducts(page);
  await page.evaluate(() => saveNutritionProduct({ source: "packaging_label", name: "Fotoprodukt", kcal: 100, basis_amount: 100 }));
  const editor = page.locator("#nutritionExtraction");
  await editor.locator('[name="package_amount"]').fill("12000");
  await editor.locator('[name="basis_unit"]').selectOption("portion");
  await expect(editor.locator('[name="package_amount"]')).toHaveValue("");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0].body).toMatchObject({ basis_unit: "portion", package_amount: null });
});
