const { test, expect } = require("@playwright/test");

// #4992 (#4951): the search on the Produkte tab lists the own products and offers "Online suchen" below them;
// the databases are asked only by the tap, and a hit is saved through the product form.
test.use({ serviceWorkers: "block" });

const OWN = { id: "own-gouda", name: "Gouda Geschmack", brand: "Violife", barcode: null, origin: "own", source: "manual", basis_amount: 100, basis_unit: "g", kcal: 280, carbs_g: 2, protein_g: 1, fat_g: 24, sugar_g: null, fiber_g: null, salt_g: null, usage_count: 0, last_used: null, missing_fields: [] };
const OFF = { id: "off:4006381333931", name: "Gouda jung", brand: "Beispiel", source: "Open Food Facts", basis_amount: 100, basis_unit: "g", per_100: { kcal: 356, carbs_g: 0, protein_g: 25, fat_g: 28 } };
const BLS = { id: "bls:M123456", name: "Gouda, 48 % F. i. Tr.", source: "Max Rubner-Institut (2025): Bundeslebensmittelschlüssel (BLS), Version 4.0", basis_amount: 100, basis_unit: "g", per_100: { kcal: 356, carbs_g: 0, protein_g: 25, fat_g: 28 } };

test("@responsive Produkte suchen offers Online suchen, asks only by tap and saves a hit through the form", async ({ page }) => {
  const asked = [];
  const saved = [];
  const starred = [];
  await page.route("**/api/nutrition/products**", async (route) => {
    const request = route.request();
    const { pathname, searchParams } = new URL(request.url());
    if (request.method() === "GET") return route.fulfill({ json: { ok: true, products: searchParams.get("q") === "Gouda" ? [OWN] : [] } });
    const body = request.postDataJSON();
    if (pathname.endsWith("/favorite")) {
      starred.push(body);
      return route.fulfill({ json: { ok: true, product: { ...OWN, id: body.id, favorite: 1 } } });
    }
    if (pathname.endsWith("/lookup")) {
      asked.push(body);
      return route.fulfill({ json: { ok: true, foods: [OFF, { ...BLS, group: "dairy" }], local: false, failed_sources: ["yazio"], failed_reasons: { yazio: "food_database_unavailable" }, hints: [] } });
    }
    saved.push(body);
    return route.fulfill({ json: { ok: true, product: { ...OWN, ...body, id: "own-new", basis_unit: null } } });
  });
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  const online = page.locator("#nutritionOnlineSearch");
  await expect(online).toBeHidden();
  await page.locator("#nutritionProductQuery").fill("Gouda");
  await page.locator("#nutritionProductSearch").getByRole("button", { name: "Suchen" }).click();
  await expect(page.locator("#nutritionProducts").getByText("Violife · Gouda Geschmack")).toBeVisible();
  await expect(online.getByRole("button", { name: "Online suchen" })).toBeVisible();
  expect(asked).toEqual([]);

  await online.getByRole("button", { name: "Online suchen" }).click();
  await expect(online.getByRole("heading", { name: "Online-Datenbanken (2)" })).toBeVisible();
  expect(asked).toEqual([{ query: "Gouda", online: true }]);
  await expect(online).toContainText("Yazio nicht erreichbar.");
  const hit = online.locator(".nutrition-product-card", { hasText: "Gouda, 48 % F. i. Tr." });
  await expect(hit.locator(".nutrition-origin")).toHaveText("BLS 4.0");
  await expect(online.locator(".nutrition-product-card", { hasText: "Gouda jung" }).locator(".nutrition-origin")).toHaveText("Open Food Facts");

  // A hit names its food group where one is known, and its star stores the food and marks it by its database id
  // (#4993); the card stays and shows the star set. The ⊘ is for stored products.
  await expect(hit.locator(".grp-chip")).toHaveText("Milch");
  await expect(online.locator(".nutrition-product-card", { hasText: "Gouda jung" }).locator(".grp-chip")).toHaveCount(0);
  await hit.getByRole("button", { name: /Als Favorit markieren/ }).click();
  await expect(hit.getByRole("button", { name: /Favorit entfernen: / })).toHaveAttribute("aria-pressed", "true");
  expect(starred).toEqual([{ id: "bls:M123456", favorite: true }]);
  await expect(hit.getByRole("button", { name: /Nicht vorschlagen/ })).toHaveCount(0);
  const star = await hit.getByRole("button", { name: /Favorit entfernen: / }).boundingBox();
  expect(Math.min(star.width, star.height)).toBeGreaterThanOrEqual(44);
  await online.locator(".nutrition-product-card", { hasText: "Gouda jung" }).getByRole("button", { name: /Als Favorit markieren/ }).click();
  expect(starred.at(-1)).toEqual({ id: "off:4006381333931", favorite: true });

  // "Lokal speichern" opens the form and saves only there.
  await hit.getByRole("button", { name: "Lokal speichern" }).click();
  const editor = page.locator("#nutritionExtraction");
  await expect(editor.locator('[name="name"]')).toHaveValue("Gouda, 48 % F. i. Tr.");
  expect(saved).toEqual([]);
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => saved.length).toBe(1);
  expect(saved[0]).toMatchObject({ name: "Gouda, 48 % F. i. Tr.", source: "bls", external_id: "bls:M123456", confirmed: true });
  expect(saved[0].id || "").toBe("");
  // The saved hit is an own product: the answer is gone and the button is offered afresh.
  await expect(online.getByRole("heading", { name: /Online-Datenbanken/ })).toHaveCount(0);
  await expect(online.getByRole("button", { name: "Online suchen" })).toBeVisible();

  // A search of one character has no online button.
  await page.locator("#nutritionProductQuery").fill("G");
  await page.locator("#nutritionProductSearch").getByRole("button", { name: "Suchen" }).click();
  await expect(online).toBeHidden();
});
