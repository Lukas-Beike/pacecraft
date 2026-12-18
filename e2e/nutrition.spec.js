const { test, expect } = require("./helpers/today");
const { productSection, openProductSection, saveManualProduct } = require("./helpers/nutrition");

test("@responsive an empty nutrition diary reads its sentence below the energy cards and keeps saved meals in Produkte", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("#nutritionStatus")).not.toContainText("wird geladen");
  await expect(page.locator("#nutritionEntries .nutrition-card")).toHaveCount(0);
  // An empty day shows no row of missing tiles; its sentence reads below the energy cards, with no button (#3936 G-13, #4265).
  await expect(page.locator("#nutritionTotals")).toBeHidden();
  await expect(page.locator("#nutritionEmptyDay")).toHaveText("Noch keine Mahlzeiten erfasst.");
  await expect(page.locator("#nutritionStatus")).toHaveText("");
  await expect(page.getByRole("button", { name: "Dem Coach sagen" })).toHaveCount(0);
  // The sentence reads below the energy cards (and so below the date toolbar), where the meal list would be.
  const below = async () => page.evaluate(() => {
    const top = (selector) => document.querySelector(selector).getBoundingClientRect();
    const energy = top("#nutritionEnergy");
    return top("#nutritionEmptyDay").top >= energy.bottom && energy.top >= top(".nutrition-toolbar").bottom;
  });
  await expect.poll(below).toBe(true);
  // A future day names itself (#4037).
  await page.locator("#nutritionNext").click();
  await expect(page.locator("#nutritionEmptyDay")).toHaveText("Dieser Tag liegt in der Zukunft.");
  await page.locator("#nutritionToday").click();
  await expect(page.locator("#nutritionEmptyDay")).toHaveText("Noch keine Mahlzeiten erfasst.");
  // Saved meals (#3952) live under Produkte, not in the diary: no own segment, and the list is hidden here.
  await expect(page.locator('[data-nutrition-segment="meals"], #nutritionMeals')).toHaveCount(0);
  await expect(page.locator("#nutritionTemplates")).toBeHidden();
  await expect(page.locator("#nutritionDefine, #nutritionLog, #trainingFueling")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("@responsive nutrition product library supports review, local save and favorites", async ({ page }) => {
  const productName = `Fixture Whey ${Date.now()}`;
  const barcode = String(Date.now()).slice(-13);
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  const editor = await saveManualProduct(page, { name: productName, brand: "Fixture", barcode, kcal: "380", protein_g: "72", basis_amount: "100", basis_unit: "g" });
  await expect(page.locator("#nutritionProductStatus")).toContainText("lokal gespeichert");
  await page.reload();
  await expect(productSection(page, "favorites")).not.toHaveAttribute("open", "");
  await expect(productSection(page, "all")).not.toHaveAttribute("open", "");
  const cards = await openProductSection(page, "all");
  let card = cards.filter({ hasText: productName });
  await expect(card).toContainText("72,0 g");
  await expect(card).toContainText("eigen");
  await expect(card).toContainText("fehlt: Kohlenhydrate");

  await card.getByRole("button", { name: "Bearbeiten" }).click();
  await editor.locator('[name="protein_g"]').fill("73");
  // The food group is the athlete's tag: "automatisch" first, none until chosen (#4993).
  const group = editor.getByLabel("Lebensmittelgruppe");
  await expect(group).toHaveValue("");
  await expect(group.locator("option").first()).toHaveText("automatisch");
  await expect(card.locator(".grp-chip")).toHaveCount(0);
  await group.selectOption("dairy");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect(card).toContainText("73,0 g");
  await expect(card.locator(".grp-chip")).toHaveText("Milch");

  await card.getByRole("button", { name: "Verwenden" }).click();
  await page.locator("#nutritionProductUseAmount").fill("25");
  // Each action names where the product goes (#4037); the Coach message is not offered with the Coach off.
  await expect(page.locator("#nutritionProductUseDialog").getByRole("button")).toHaveText(["Abbrechen", "Ins Tagebuch eintragen"]);
  await expect(page.locator("#nutritionProductUseDialog").getByLabel("Eintragen in")).toBeVisible();
  await page.goto("/#nutrition/products");
  await page.reload();
  await openProductSection(page, "all");
  await card.getByRole("button", { name: "Verwenden" }).click();
  await page.locator("#nutritionProductUseAmount").fill("50");
  await expect(page.locator("#nutritionProductUseMeal")).toHaveValue("");
  await page.locator("#nutritionProductUseAdd").click();
  await expect(page.locator("#nutritionProductStatus")).toContainText("als Snack erfasst");
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#nutritionEntries .nutrition-card").filter({ hasText: "Snack" }).filter({ hasText: productName })).toHaveCount(1);
  // A product can also start a new Frühstück, Mittagessen or Abendessen; the snack stays the default (#4271).
  await page.goto("/#nutrition/products");
  await page.reload();
  await openProductSection(page, "all");
  await card.getByRole("button", { name: "Verwenden" }).click();
  await expect(page.locator("#nutritionProductUseMeal option").nth(4)).toBeAttached();
  expect((await page.locator("#nutritionProductUseMeal option").allTextContents()).slice(0, 4)).toEqual(["Neues Frühstück", "Neues Mittagessen", "Neues Abendessen", "Neuer Snack"]);
  await expect(page.locator("#nutritionProductUseMeal")).toHaveValue("");
  await page.locator("#nutritionProductUseMeal").selectOption("new:breakfast");
  // The time of a new meal is entered with it, prefilled with now; an existing meal keeps its own (#4741).
  const time = page.locator("#nutritionProductUseDialog").getByLabel("Uhrzeit");
  await expect(time).toBeVisible();
  await expect(time).toHaveValue(/^\d{2}:\d{2}$/);
  await time.fill("07:30");
  const posted = page.waitForRequest((request) => request.method() === "POST" && new URL(request.url()).pathname === "/api/nutrition/entry");
  await page.locator("#nutritionProductUseAdd").click();
  const body = (await posted).postDataJSON();
  expect([body.meal_type, body.meal_time]).toEqual(["breakfast", "07:30"]);
  await expect(page.locator("#nutritionProductStatus")).toContainText("als Frühstück erfasst");
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#nutritionEntries .nutrition-card").filter({ hasText: "07:30 · Frühstück" }).filter({ hasText: productName })).toHaveCount(1);
  await page.goto("/#nutrition/products");
  await page.reload();
  await openProductSection(page, "all");
  await card.getByRole("button", { name: "Verwenden" }).click();
  await expect(page.locator("#nutritionProductUseMeal option").nth(4)).toBeAttached();
  await page.locator("#nutritionProductUseMeal").selectOption({ index: 4 });
  await expect(page.locator("#nutritionProductUseDialog").getByLabel("Uhrzeit")).toBeHidden();
  await page.locator("#nutritionProductUseCancel").click();
  await page.goto("/#nutrition/products");
  await page.reload();
  await openProductSection(page, "all");
  await card.getByRole("button", { name: /Als Favorit markieren/ }).click();
  // The card moves from Alle Produkte to Favoriten: a favorite is not listed twice.
  await expect(card).toHaveCount(0);
  const favorites = await openProductSection(page, "favorites");
  card = favorites.filter({ hasText: productName });
  await expect(card).toHaveCount(1);
  await expect(card.getByRole("button", { name: /Favorit entfernen/ })).toHaveAttribute("aria-pressed", "true");
  await expect(cards.filter({ hasText: productName })).toHaveCount(0);
  await expect(card.locator(".grp-chip")).toHaveText("Milch");

  // "Nicht vorschlagen" (#4993): the ⊘ marks the product with a chip and a receipt; the receipt's undo takes it back.
  const block = card.getByRole("button", { name: `Nicht vorschlagen: ${productName}` });
  await expect(block).toHaveAttribute("aria-pressed", "false");
  await expect(card).not.toContainText("nicht vorschlagen");
  await block.click();
  const productStatus = page.locator("#nutritionProductStatus");
  await expect(productStatus).toContainText(`„${productName}“ wird nicht vorgeschlagen.`);
  await expect(card).toContainText("nicht vorschlagen");
  await expect(block).toHaveAttribute("aria-pressed", "true");
  await productStatus.getByRole("button", { name: "Rückgängig" }).click();
  await expect(productStatus).toContainText("Zurückgenommen.");
  await expect(card).not.toContainText("nicht vorschlagen");
  await expect(block).toHaveAttribute("aria-pressed", "false");

  // An own product is archived at once (G-03); its undo line follows.
  await card.getByRole("button", { name: "Löschen" }).click();
  await expect(card).toHaveCount(0);
});

// #3435: every product shows how often it was logged, most used first; a new product is
// selected for a meal at once and counts once it is logged.
test("@responsive products show their use count, most used first, and a new one is selected at once", async ({ page }) => {
  const productName = `Zählprodukt ${Date.now()}`;
  await page.goto("/#nutrition/products");
  await page.locator("#nutritionProductManual").click();
  const editor = page.locator("#nutritionExtraction");
  await editor.locator('[name="name"]').fill(productName);
  await editor.locator('[name="kcal"]').fill("86");
  await editor.locator('[name="basis_amount"]').fill("100");
  await editor.locator('[name="basis_unit"]').selectOption("g");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  // Confirmed: the meal entry opens with the new product, no search needed.
  const dialog = page.locator("#nutritionProductUseDialog");
  await expect(dialog).toBeVisible();
  await expect(page.locator("#nutritionProductUseName")).toHaveText(productName);
  await page.locator("#nutritionProductUseAmount").fill("200");
  await page.locator("#nutritionProductUseAdd").click();
  await expect(page.locator("#nutritionProductStatus")).toContainText("als Snack erfasst");
  await expect(dialog).toBeHidden();
  // A second new product, not logged, ranks below the logged one.
  const unused = `${productName} ungenutzt`;
  await page.locator("#nutritionProductManual").click();
  await editor.locator('[name="name"]').fill(unused);
  await editor.locator('[name="kcal"]').fill("50");
  await editor.locator('[name="basis_amount"]').fill("100");
  await editor.locator('[name="basis_unit"]').selectOption("g");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect(dialog).toBeVisible();
  await page.locator("#nutritionProductUseCancel").click();
  const cards = await openProductSection(page, "all");
  await expect(cards.filter({ hasText: productName }).first().locator(".nutrition-usage")).toHaveText("1-mal erfasst");
  await expect(cards.filter({ hasText: unused }).locator(".nutrition-usage")).toHaveText("0-mal erfasst");
  // The counts never rise down the list, and the logged product comes first.
  const counts = (await cards.locator(".nutrition-usage").allTextContents()).map((text) => Number.parseInt(text, 10));
  expect(counts).toEqual([...counts].sort((a, b) => b - a));
  const names = await cards.locator("h3").allTextContents();
  expect(names.indexOf(productName)).toBeLessThan(names.indexOf(unused));
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
});

// #3452: a stored portion and package are shown on the card and fill the amount as quick choices.
test("@responsive a product's portion and package fill the amount as quick choices", async ({ page }) => {
  const productName = `Größenprodukt ${Date.now()}`;
  await page.goto("/#nutrition/products");
  await page.locator("#nutritionProductManual").click();
  const editor = page.locator("#nutritionExtraction");
  await editor.locator('[name="name"]').fill(productName);
  await editor.locator('[name="kcal"]').fill("63");
  await editor.locator('[name="basis_amount"]').fill("100");
  // A product counted per portion takes no size; per gram it takes both.
  await editor.locator('[name="basis_unit"]').selectOption("portion");
  await expect(editor.locator('[name="portion_amount"]')).toBeHidden();
  await expect(editor.locator('[name="package_amount"]')).toBeHidden();
  await editor.locator('[name="basis_unit"]').selectOption("g");
  await expect(editor.getByLabel("Portion (g)")).toBeVisible();
  await editor.locator('[name="portion_amount"]').fill("150");
  await editor.locator('[name="package_amount"]').fill("450.5");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  const dialog = page.locator("#nutritionProductUseDialog");
  const amount = page.locator("#nutritionProductUseAmount");
  await expect(dialog).toBeVisible();
  // The portion is preselected; a chip fills the amount, which stays editable.
  const chips = dialog.locator("#nutritionProductUseSizes label.chip");
  await expect(chips).toHaveText(["1 Portion · 150 g", "½ Packung · 225,3 g", "1 Packung · 450,5 g"]);
  await expect(amount).toHaveValue("150");
  await expect(dialog.getByRole("radio", { name: "1 Portion · 150 g" })).toBeChecked();
  await chips.filter({ hasText: "½ Packung" }).click();
  // Half of 450.5 g is rounded to the field's 0.1 steps, so it stays valid.
  await expect(amount).toHaveValue("225.3");
  expect(await amount.evaluate((input) => input.checkValidity())).toBeTruthy();
  await amount.fill("200");
  await expect(dialog.getByRole("radio", { checked: true })).toHaveCount(0);
  await page.locator("#nutritionProductUseCancel").click();
  const cards = await openProductSection(page, "all");
  const card = cards.filter({ hasText: productName }).first();
  await expect(card.locator("small")).toContainText("Basis: 100 g · Portion 150 g · Packung 450,5 g");
  // Without a stored size there are no chips and the amount starts at the basis.
  await page.locator("#nutritionProductManual").click();
  await editor.locator('[name="name"]').fill(`${productName} ohne Größe`);
  await editor.locator('[name="kcal"]').fill("50");
  await editor.locator('[name="basis_amount"]').fill("100");
  await editor.locator('[name="basis_unit"]').selectOption("g");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect(dialog).toBeVisible();
  await expect(dialog.locator("#nutritionProductUseSizes")).toBeHidden();
  await expect(amount).toHaveValue("100");
  await page.locator("#nutritionProductUseCancel").click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
});

// #3444: "Aufräumen" names the products not used for the chosen days, lists them, removes them
// in one run and one "Rückgängig" brings all of them back.
test("@responsive the cleanup counts, lists, removes and restores unused products in one run", async ({ page }) => {
  const name = `Aufräumprodukt ${Date.now()}`;
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.evaluate((productName) => api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ name: productName, basis_amount: 100, basis_unit: "g", kcal: 80, carbs_g: 1, protein_g: 1, fat_g: 1, source: "manual", confirmed: true }) }), name);
  await page.reload();
  const cards = await openProductSection(page, "all");
  await expect(cards.filter({ hasText: name }).locator(".nutrition-last-use")).toContainText("nie genutzt · angelegt");
  await page.getByRole("button", { name: "Aufräumen" }).click();
  const dialog = page.locator("#nutritionCleanupDialog");
  await expect(dialog).toBeVisible();
  await expect(page.locator("#nutritionCleanupDays")).toHaveValue("90");
  const count = page.locator("#nutritionCleanupCount");
  await expect(count).toHaveText(/^\d+ Produkte? werden? gelöscht\.$/);
  await page.locator("#nutritionCleanupDays").selectOption("365");
  await expect(count).toHaveText(/^\d+ Produkte? werden? gelöscht\.$/);
  const total = Number.parseInt(await count.textContent(), 10);
  await page.locator("#nutritionCleanupList > summary").click();
  await expect(page.locator("#nutritionCleanupList li")).toHaveCount(total);
  await expect(page.locator("#nutritionCleanupList")).toContainText(name);
  const confirm = page.locator("#nutritionCleanupConfirm");
  await expect(confirm).toHaveText(`${total} löschen`);
  await confirm.click();
  await expect(dialog).toBeHidden();
  const status = page.locator("#nutritionProductStatus");
  await expect(status).toContainText(`${total} ${total === 1 ? "Produkt" : "Produkte"} gelöscht.`);
  await expect(cards.filter({ hasText: name })).toHaveCount(0);
  await status.getByRole("button", { name: "Rückgängig" }).click();
  await expect(status).toContainText("Zurückgenommen.");
  await expect(cards.filter({ hasText: name })).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
});

// #4926: a saved correction of a product's values asks whether the past meals that used it follow; "Nur das
// Produkt" leaves them, the confirmed run corrects them and one "Rückgängig" restores them.
test("@responsive a corrected product asks before it corrects the past meals, with one undo", async ({ page }, testInfo) => {
  const name = `Korrekturprodukt ${Date.now()}`;
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  const day = await page.evaluate(() => addDateKey(timezoneDateKey(state.data?.profile?.timezone, new Date()), -5));
  const kcalOfMeal = () => page.evaluate(async ([date, entryId]) => (await api(`/api/nutrition/day?date=${date}`)).entries.find((entry) => entry.id === entryId).kcal, [day, mealId]);
  const product = await page.evaluate((productName) => api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ name: productName, basis_amount: 100, basis_unit: "g", kcal: 80, carbs_g: 10, protein_g: 5, fat_g: 1, source: "manual", confirmed: true }) }), name);
  const mealId = (await page.evaluate(([id, date]) => api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ product_id: id, amount: 200, unit: "g", meal_date: date, meal_type: "breakfast" }) }), [product.product.id, day])).entry.id;
  await page.reload();
  const cards = await openProductSection(page, "all");
  const dialog = page.locator("#nutritionRepriceDialog");
  const edit = async (kcal, protein) => {
    await cards.filter({ hasText: name }).getByRole("button", { name: "Bearbeiten" }).click();
    const editor = page.locator("#nutritionExtraction");
    await editor.locator('[name="kcal"]').fill(kcal);
    await editor.locator('[name="protein_g"]').fill(protein);
    await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  };
  // A new value, the meal of five days ago: 200 g go from 160 to 120 kcal and from 10 to 14 g protein.
  await edit("60", "7");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("heading")).toHaveText("Frühere Einträge korrigieren?");
  await expect(dialog.locator("#nutritionRepriceText")).toHaveText(`${name} steckt in 1 früheren Eintrag an 1 Tag. Mit den neuen Werten: −40 kcal, Protein +4 g.`);
  await dialog.locator("summary").click();
  await expect(dialog.locator("li")).toHaveText([`${day.slice(8, 10)}.${day.slice(5, 7)}. · Frühstück · 160 → 120 kcal`]);
  await expect(dialog.getByRole("button")).toHaveText(["1 Eintrag korrigieren", "Nur das Produkt"]);
  await dialog.screenshot({ path: testInfo.outputPath("real-fix-dialog.png") });
  // Nothing is preselected: "Nur das Produkt" closes, the product stays saved and the meal keeps its old value.
  await dialog.getByRole("button", { name: "Nur das Produkt" }).click();
  await expect(dialog).toBeHidden();
  expect(await kcalOfMeal()).toBe(160);
  // The meal still differs, so the next saved change asks again; now the athlete corrects.
  await edit("50", "7");
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "1 Eintrag korrigieren" }).click();
  await expect(dialog).toBeHidden();
  const status = page.locator("#nutritionProductStatus");
  await expect(status).toContainText("1 Eintrag korrigiert.");
  expect(await kcalOfMeal()).toBe(100);
  await status.getByRole("button", { name: "Rückgängig" }).click();
  await expect(status).toContainText("Zurückgenommen.");
  expect(await kcalOfMeal()).toBe(160);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
});

test("@responsive the product list has sections, markers and the same four actions for own and database products", async ({ page }) => {
  const nutrients = { kcal: 46, carbs_g: 6.7, protein_g: 1, fat_g: 1.5, sugar_g: 4, fiber_g: 0, salt_g: 0.1 };
  const base = { basis_amount: 100, basis_unit: "g", status: "active", filled_fields: {}, favorite: 0, ...nutrients };
  const products = [
    { ...base, id: "yazio:0a1b2c3d-0000-4000-8000-000000000001", name: "Apfelmus", brand: "", barcode: "4000000000031", origin: "yazio", source: "yazio", fetched_at: "2026-09-30", favorite: 1 },
    { ...base, id: "off:4006381333931", name: "Haferdrink", brand: "Beispiel", barcode: "4006381333931", origin: "open_food_facts", source: "open_food_facts", fetched_at: "2026-10-01", sugar_g: null, salt_g: null },
    { ...base, id: "own-musli", name: "Müsli", brand: "Fixture", barcode: null, origin: "own", source: "manual", fetched_at: null, sugar_g: null, salt_g: null, group: "whole_grain" },
    { ...base, id: "own-whey", name: "Whey", brand: "Fixture", barcode: "4000000000017", origin: "own", source: "manual", fetched_at: null },
  ];
  const requests = { listed: [], favorite: [], notSuggest: [], put: [], refresh: [], forget: [] };
  const withMissing = (product) => ({ ...product, missing_fields: ["kcal", "carbs_g", "protein_g", "fat_g", "sugar_g", "fiber_g", "salt_g"].filter((key) => product[key] == null) });
  await page.route("**/api/nutrition/products**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const find = (id) => products.find((product) => product.id === id);
    if (request.method() === "GET") {
      const term = (url.searchParams.get("q") || "").toLowerCase();
      requests.listed.push(url.searchParams.get("scope") + ":" + term);
      return route.fulfill({ json: { ok: true, products: products.filter((product) => !term || [product.name, product.brand, product.barcode].join(" ").toLowerCase().includes(term)).map(withMissing) } });
    }
    const body = request.postDataJSON();
    if (url.pathname.endsWith("/favorite")) { requests.favorite.push(body); find(body.id).favorite = body.favorite ? 1 : 0; return route.fulfill({ json: { ok: true, product: find(body.id) } }); }
    if (url.pathname.endsWith("/not-suggest")) {
      requests.notSuggest.push(body);
      find(body.id).not_suggest = body.not_suggest || undefined;
      return route.fulfill({ json: { ok: true, product: find(body.id), change: { id: "00000000-0000-4000-8000-000000000001", entity_type: "nutrition_product", action: "update", after_hash: "h" } } });
    }
    if (url.pathname.endsWith("/database/refresh")) {
      requests.refresh.push(body);
      return route.fulfill({ status: 400, json: { ok: false, error: "Zum Aktualisieren braucht das Produkt eine EAN.", reason: "nutrition_product_barcode_missing" } });
    }
    if (url.pathname.endsWith("/database/delete")) { requests.forget.push(body); products.splice(products.indexOf(find(body.id)), 1); return route.fulfill({ json: { ok: true, id: body.id, status: "removed" } }); }
    if (request.method() === "PUT") { requests.put.push(body); Object.assign(find(body.id), body); return route.fulfill({ json: { ok: true, product: find(body.id) } }); }
    return route.continue();
  });
  await page.goto("/#nutrition/products");
  await expect(productSection(page, "all")).toBeAttached();

  // Both sections are collapsed and count their entries and their incomplete ones.
  const favoritesSummary = productSection(page, "favorites").locator("summary");
  const allSummary = productSection(page, "all").locator("summary");
  await expect(favoritesSummary).toHaveText("Favoriten (1)");
  await expect(allSummary).toHaveText("Alle Produkte (3) ⚠ 2 unvollständig");
  await expect(allSummary.getByRole("img", { name: "2 unvollständig" })).toBeVisible();
  await expect(favoritesSummary.getByRole("img")).toHaveCount(0);
  await expect(productSection(page, "favorites")).not.toHaveAttribute("open", "");
  await expect(productSection(page, "all")).not.toHaveAttribute("open", "");
  await expect(page.locator("#nutritionDatabase")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Datenbank" })).toHaveCount(0);

  // One list by name; each card names its origin and what it lacks.
  const cards = await openProductSection(page, "all");
  // The favorite Apfelmus is listed under Favoriten only, not again here.
  await expect(cards).toHaveCount(3);
  await expect(cards.locator("h3")).toHaveText(["Beispiel · Haferdrink", "Fixture · Müsli", "Fixture · Whey"]);
  await expect(cards.filter({ hasText: "Apfelmus" })).toHaveCount(0);
  const oat = cards.filter({ hasText: "Haferdrink" });
  await expect(oat).toContainText("Datenbank · Stand 01.10.2026");
  await expect(oat).toContainText("EAN 4006381333931 · Basis: 100 g");
  await expect(oat.getByRole("img", { name: "Unvollständig, es fehlen: Zucker, Salz" })).toHaveText("⚠ fehlt: Zucker, Salz");
  await expect(cards.filter({ hasText: "Whey" })).toContainText("eigen");
  await expect(cards.filter({ hasText: "Whey" }).getByRole("img")).toHaveCount(0);
  for (const name of ["Verwenden", "Bearbeiten", "Aktualisieren", "Löschen"]) await expect(cards.getByRole("button", { name })).toHaveCount(3);
  await expect(cards.getByRole("button", { name: /Favorit/ })).toHaveCount(3);
  await expect(cards.getByRole("button", { name: /^Nicht vorschlagen: / })).toHaveCount(3);
  await expect(page.getByRole("button", { name: "Lokal speichern" })).toHaveCount(0);
  // The group chip names a known food group in German, only where one is known (#4993).
  await expect(cards.locator(".grp-chip")).toHaveText(["Vollkorn"]);
  await expect(cards.filter({ hasText: "Müsli" }).locator(".grp-chip")).toHaveCount(1);

  // The ⊘ marks a product "nicht vorschlagen" with a chip and the usual receipt (#4993).
  const whey = cards.filter({ hasText: "Whey" });
  const wheyBlock = whey.getByRole("button", { name: "Nicht vorschlagen: Whey" });
  await expect(wheyBlock).toHaveAttribute("aria-pressed", "false");
  await wheyBlock.click();
  await expect(page.locator("#nutritionProductStatus")).toContainText("„Whey“ wird nicht vorgeschlagen.");
  await expect(page.locator("#nutritionProductStatus").getByRole("button", { name: "Rückgängig" })).toBeVisible();
  expect(requests.notSuggest).toEqual([{ id: "own-whey", not_suggest: true }]);
  await expect(whey.locator(".nosug-chip")).toHaveText("nicht vorschlagen");
  await expect(whey.getByRole("button", { name: "Nicht vorschlagen: Whey" })).toHaveAttribute("aria-pressed", "true");
  const box = await whey.getByRole("button", { name: "Nicht vorschlagen: Whey" }).boundingBox();
  expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
  await whey.getByRole("button", { name: "Nicht vorschlagen: Whey" }).click();
  await expect(page.locator("#nutritionProductStatus")).toContainText("„Whey“ wird wieder vorgeschlagen.");
  await expect(whey.locator(".nosug-chip")).toHaveCount(0);
  expect(requests.notSuggest.at(-1)).toEqual({ id: "own-whey", not_suggest: false });

  // A database entry can be marked as a favorite; its card moves from Alle Produkte to Favoriten.
  await oat.getByRole("button", { name: /Als Favorit markieren/ }).click();
  await expect(favoritesSummary).toHaveText("Favoriten (2) ⚠ 1 unvollständig");
  await expect(allSummary).toHaveText("Alle Produkte (2) ⚠ 1 unvollständig");
  expect(requests.favorite).toEqual([{ id: "off:4006381333931", favorite: true }]);
  await expect(cards.filter({ hasText: "Haferdrink" })).toHaveCount(0);
  const favoriteCards = await openProductSection(page, "favorites");
  const favoriteOat = favoriteCards.filter({ hasText: "Haferdrink" });
  await expect(favoriteOat).toHaveCount(1);

  // Its editor shows name, brand, EAN and basis read only and sends only nutrient values and sizes (#4440).
  await favoriteOat.getByRole("button", { name: "Bearbeiten" }).click();
  const editor = page.locator("#nutritionExtraction");
  await expect(editor).toBeVisible();
  for (const name of ["name", "brand", "barcode", "basis_amount", "basis_unit"]) await expect(editor.locator(`[name="${name}"]`)).toBeDisabled();
  await expect(editor.locator('[name="name"]')).toHaveValue("Haferdrink");
  await editor.locator('[name="sugar_g"]').fill("3.5");
  await editor.locator('[name="salt_g"]').fill("0.1");
  await editor.getByRole("button", { name: "Nährwerte speichern" }).click();
  await expect(page.locator("#nutritionProductStatus")).toContainText("Nährwerte von „Haferdrink“ gespeichert.");
  expect(requests.put).toEqual([{ id: "off:4006381333931", kcal: 46, carbs_g: 6.7, protein_g: 1, fat_g: 1.5, sugar_g: 3.5, fiber_g: 0, salt_g: 0.1, saturated_fat_g: null, portion_amount: null, portion_unit: null, package_amount: null, package_unit: null, confirmed: true }]);
  await expect(favoritesSummary).toHaveText("Favoriten (2)");
  await expect(allSummary).toHaveText("Alle Produkte (2) ⚠ 1 unvollständig");
  await expect(favoriteOat.getByRole("img")).toHaveCount(0);

  // An own product without an EAN is re-checked by its BLS name (#5099); without one the editor takes the EAN.
  const musli = cards.filter({ hasText: "Müsli" });
  await musli.getByRole("button", { name: "Aktualisieren" }).click();
  await expect(page.locator("#nutritionProductStatus")).toHaveText("Keine EAN und kein eindeutiger BLS-Name. EAN unter Bearbeiten eintragen.");
  expect(requests.refresh).toEqual([{ id: "own-musli" }]);
  await musli.getByRole("button", { name: "Bearbeiten" }).click();
  await expect(editor.locator('[name="barcode"]')).toBeEnabled();
  await expect(editor.locator('[name="name"]')).toBeEnabled();
  await editor.getByRole("button", { name: "Abbrechen" }).click();

  // Deleting a database entry asks first and removes it from the database.
  await favoriteOat.getByRole("button", { name: "Löschen" }).click();
  await expect(page.locator("#confirmationDialog")).toContainText("Der Eintrag „Haferdrink“ wird aus der Datenbank entfernt.");
  await page.locator("#confirmationDialogAccept").click();
  await expect(favoriteCards).toHaveCount(1);
  await expect(cards).toHaveCount(2);
  expect(requests.forget).toEqual([{ id: "off:4006381333931", confirmed: true }]);
  await expect(page.locator("#nutritionProductStatus")).toContainText("aus der Datenbank entfernt");

  // A search covers all products and opens the sections with hits.
  await allSummary.click();
  await expect(productSection(page, "all")).not.toHaveAttribute("open", "");
  await page.locator("#nutritionProductQuery").fill("4000000000017");
  await page.locator("#nutritionProductSearch").getByRole("button", { name: "Suchen" }).click();
  await expect(cards).toHaveCount(1);
  await expect(productSection(page, "all")).toHaveAttribute("open", "");
  await expect(productSection(page, "favorites")).not.toHaveAttribute("open", "");
  expect(requests.listed.at(-1)).toBe("all:4000000000017");
  // A background state reload and the route render keep the search (#4272): checked once, right after each read.
  const reads = requests.listed.length;
  const reloaded = page.waitForResponse((response) => response.url().includes("/api/nutrition/products?scope=all"));
  await page.evaluate(() => render(state.data));
  await reloaded;
  expect(requests.listed.slice(reads)).toEqual(["all:4000000000017"]);
  await expect(cards).toHaveCount(1);
  const rendered = page.waitForResponse((response) => response.url().includes("/api/nutrition/products?scope=all"));
  await page.evaluate(() => renderActiveRoute("nutrition", "nutrition/products"));
  await rendered;
  expect(requests.listed.filter((item) => item.startsWith("all:")).at(-1)).toBe("all:4000000000017");
  await expect(cards).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("@responsive closing the barcode dialog stops a late Android Chromium camera stream", async ({ page }) => {
  await page.addInitScript(() => {
    window.__nutritionCamera = { resolve: null, stopped: 0 };
    const mediaDevices = navigator.mediaDevices || {};
    Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: mediaDevices });
    Object.defineProperty(mediaDevices, "getUserMedia", {
      configurable: true,
      value: () => new Promise((resolve) => { window.__nutritionCamera.resolve = resolve; }),
    });
    window.BarcodeDetector = class { constructor() {} async detect() { return []; } };
  });
  await page.goto("/#nutrition/products");
  await page.locator("#nutritionBarcodeButton").click();
  await expect(page.locator("#nutritionBarcodeDialog")).toBeVisible();
  await expect(page.locator("#nutritionBarcodeDialog #nutritionBarcodeVideo")).toBeAttached();
  await page.locator("#nutritionBarcodeCancel").click();
  await page.evaluate(() => window.__nutritionCamera.resolve({ getTracks: () => [{ stop: () => { window.__nutritionCamera.stopped += 1; } }] }));
  await expect.poll(() => page.evaluate(() => window.__nutritionCamera.stopped)).toBe(1);
  await expect(page.locator("#nutritionBarcodeDialog")).toBeHidden();
});

test("@responsive Open Food Facts lookup can be explicitly saved into the local product library", async ({ page }) => {
  let savedPayload;
  let lookupCount = 0;
  await page.route("**/api/nutrition/products**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() === "GET") return route.fulfill({ json: { ok: true, products: [] } });
    if (path.endsWith("/lookup")) {
      lookupCount += 1;
      if (lookupCount > 1) return route.fulfill({ json: { ok: true, source: "manual", local: true, product: { ...savedPayload, id: "product-off-local" } } });
      return route.fulfill({ json: {
        ok: true, source: "open_food_facts", local: false,
        product: { id: "off:4006381333931", name: "Bio Haferdrink", brands: "Beispiel", per_100: { kcal: 46, carbs_g: 6.7, protein_g: 1, fat_g: 1.5, sugar_g: 4, fiber_g: 0, salt_g: 0.03 }, basis_amount: 100, basis_unit: "ml", source: "open_food_facts", source_url: "https://world.openfoodfacts.org/product/4006381333931" },
      } });
    }
    savedPayload = request.postDataJSON();
    return route.fulfill({ json: { ok: true, product: { ...savedPayload, id: "product-off-local", local: true } } });
  });
  await page.addInitScript(() => { window.BarcodeDetector = undefined; });
  await page.goto("/#nutrition/products");
  await page.locator("#nutritionBarcodeButton").click();
  await expect(page.locator("#nutritionBarcodeDialog")).toBeVisible();
  // Without scanning support the dialog keeps no empty camera box (#4037).
  await expect(page.locator("#nutritionBarcodeVideo")).toBeHidden();
  await page.locator("#nutritionBarcodeManual").fill("4006381333931");
  await page.locator("#nutritionBarcodeLookup").click();
  await expect(page.locator("#nutritionExtraction")).toBeVisible();
  const editor = page.locator("#nutritionExtraction");
  await expect(editor.locator('[name="name"]')).toHaveValue("Bio Haferdrink");
  await expect(editor.locator('[name="barcode"]')).toHaveValue("4006381333931");
  await expect(editor.locator('[name="sugar_g"]')).toHaveValue("4");
  await expect(editor.locator('[name="fiber_g"]')).toHaveValue("0");
  await expect(editor.locator('[name="salt_g"]')).toHaveValue("0.03");

  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => savedPayload?.name).toBe("Bio Haferdrink");
  expect(savedPayload.source).toBe("open_food_facts");
  expect(savedPayload.external_id).toBe("off:4006381333931");
  expect(savedPayload.barcode).toBe("4006381333931");
  expect(savedPayload.sugar_g).toBe(4);
  expect(savedPayload.fiber_g).toBe(0);
  expect(savedPayload.salt_g).toBe(0.03);
  // A new product opens the meal entry at once (#3435); this flow continues without it.
  await expect(page.locator("#nutritionProductUseDialog")).toBeVisible();
  await page.locator("#nutritionProductUseCancel").click();
  await page.locator("#nutritionBarcodeButton").click();
  await page.locator("#nutritionBarcodeManual").fill("4006381333931");
  await page.locator("#nutritionBarcodeLookup").click();
  await expect(page.locator("#nutritionProductStatus")).toContainText("Lokales Produkt gefunden");
  expect(lookupCount).toBe(2);
});

test.describe("diary failure interception", () => {
  test.use({ serviceWorkers: "block" });

test("@responsive a failed diary load keeps the requested date, shows one error and retries the day", async ({ page }) => {
  let failing = true;
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#nutritionStatus")).not.toContainText("wird geladen");
  await page.evaluate(() => localStorage.removeItem("coach-view-cache"));
  await page.route("**/api/nutrition/day**", (route) => failing ? route.fulfill({ status: 503, json: { error: "Dienst nicht verfügbar" } }) : route.continue());
  await page.locator("#nutritionDate").fill("2026-10-05");
  await page.locator("#nutritionDate").dispatchEvent("change");
  await expect(page.locator("#nutritionStatus")).toContainText("Ernährung konnte nicht geladen werden");
  await expect(page.locator("#nutritionDate")).toHaveValue("2026-10-05");
  await expect(page.locator("#nutritionPanel").getByText("konnte nicht geladen werden")).toHaveCount(1);
  const dayResponse = (date, status) => page.waitForResponse((response) => response.url().includes(`/api/nutrition/day?date=${date}`) && response.status() === status);
  const failedNext = dayResponse("2026-10-06", 503);
  await page.locator("#nutritionNext").click();
  await failedNext;
  await expect(page.locator("#nutritionStatus")).toContainText("Ernährung konnte nicht geladen werden");
  await expect(page.locator("#nutritionDate")).toHaveValue("2026-10-06");
  const failedPrevious = dayResponse("2026-10-05", 503);
  await page.locator("#nutritionPrevious").click();
  await failedPrevious;
  await expect(page.locator("#nutritionStatus")).toContainText("Ernährung konnte nicht geladen werden");
  await expect(page.locator("#nutritionDate")).toHaveValue("2026-10-05");
  failing = false;
  const retried = dayResponse("2026-10-05", 200);
  await page.getByRole("button", { name: "Erneut laden" }).click();
  await retried;
  await expect(page.locator("#nutritionEmptyDay")).toHaveText("Noch keine Mahlzeiten erfasst.");
  await expect(page.locator("#nutritionStatus")).not.toContainText("wird geladen");
  await expect(page.locator("#nutritionStatus")).not.toContainText("konnte nicht geladen werden");
  await expect(page.locator("#nutritionStatus").getByRole("button")).toHaveCount(0);
  await expect(page.locator("#nutritionDate")).toHaveValue("2026-10-05");
  // #3252: the energy table replaced the day expenditure card; it does not depend on the day read.
  await expect(page.locator("#nutritionEnergy [data-energy]")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
});

test("@responsive a stored database entry is refreshed on request and the list is read again", async ({ page }) => {
  let salt = null;
  let listed = 0;
  const refreshes = [];
  await page.route("**/api/nutrition/products**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname.endsWith("/database/refresh")) {
      refreshes.push(request.postDataJSON());
      salt = 0.4;
      return route.fulfill({ json: { ok: true, food: { id: "off:4006381333931" } } });
    }
    if (request.method() === "GET" && url.searchParams.get("scope") === "all") {
      listed += 1;
      return route.fulfill({ json: { ok: true, products: [{
        id: "off:4006381333931", name: "Haselnuss Riegel", brand: "Beispiel", barcode: "4006381333931", basis_amount: 100, basis_unit: "g",
        kcal: 540, carbs_g: 50, protein_g: 8, fat_g: 33, sugar_g: 40, fiber_g: 3, salt_g: salt, origin: "open_food_facts", source: "open_food_facts",
        fetched_at: "2026-10-01", favorite: 0, status: "active", filled_fields: {}, missing_fields: salt === null ? ["salt_g"] : [],
      }] } });
    }
    return route.continue();
  });
  await page.goto("/#nutrition/products");
  const cards = await openProductSection(page, "all");
  const card = cards.filter({ hasText: "Haselnuss Riegel" });
  await expect(card).toContainText("fehlt: Salz");
  await card.getByRole("button", { name: "Aktualisieren" }).click();
  await expect(page.locator("#nutritionProductStatus")).toContainText("„Haselnuss Riegel“ aktualisiert.");
  expect(refreshes).toEqual([{ id: "off:4006381333931" }]);
  // The list is read again after the refresh, so the filled value is shown.
  await expect.poll(() => listed).toBeGreaterThan(1);
  await expect(card).not.toContainText("fehlt:");
});

// #4923: the product audit marks a product's card and counts the products to check beside the
// incomplete mark. The read is mocked; no value changes.
test("@responsive the product audit marks the card and counts it in the section head", async ({ page }) => {
  await page.route("**/api/nutrition/products**", async (route) => {
    const url = new URL(route.request().url());
    if (route.request().method() !== "GET" || url.searchParams.get("scope") !== "all") return route.continue();
    const product = (id, name, audit) => ({
      id, name, brand: "Kölln", barcode: null, basis_amount: 100, basis_unit: "g", kcal: 412, carbs_g: 58.7, protein_g: 13.5, fat_g: 7, sugar_g: 1, fiber_g: 9,
      salt_g: 0.1, origin: "own", source: "manual", favorite: 0, status: "active", filled_fields: {}, missing_fields: [], usage_count: 42, last_used: null, audit,
    });
    return route.fulfill({ json: { ok: true, products: [
      product("own-oats", "Haferflocken kernig", [{ kind: "kcal_mismatch", stored: 412, computed: 352 }, { kind: "duplicate", with: { id: "off:1", name: "Haferflocken", brand: "Kölln", origin: "open_food_facts" } }]),
      product("own-fine", "Skyr natur", []),
    ] } });
  });
  await page.goto("/#nutrition/products");
  const cards = await openProductSection(page, "all");
  await expect(productSection(page, "all").locator("summary")).toContainText("⚠ 1 prüfen");
  await expect(cards.filter({ hasText: "Haferflocken kernig" })).toContainText("⚠ prüfen: kcal passen nicht zu den Makros (412 statt 352 kcal)");
  await expect(cards.filter({ hasText: "Haferflocken kernig" })).toContainText("⚠ prüfen: doppelt mit „Kölln · Haferflocken“ (Datenbank)");
  await expect(cards.filter({ hasText: "Skyr natur" })).not.toContainText("prüfen");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
});

// #3299: "Alle aktualisieren" starts one background run, shows its progress on the button and
// ends with the counts. The run is mocked: no food source is asked.
test("@responsive all products are re-checked in one run with progress and a receipt", async ({ page }) => {
  const runs = { posts: 0, reads: 0 };
  const running = (done) => ({ running: true, total: 3, done, filled: 0, unchanged: 0, skipped: 1, failed: 0, started_at: "2026-11-16T12:00:00+00:00" });
  await page.route("**/api/nutrition/products/refresh-all", async (route) => {
    if (route.request().method() === "POST") {
      runs.posts += 1;
      return route.fulfill({ json: running(1) });
    }
    runs.reads += 1;
    if (runs.posts === 0) return route.fulfill({ json: { running: false } });
    if (runs.reads < 3) return route.fulfill({ json: running(2) });
    return route.fulfill({ json: { ...running(3), running: false, filled: 1, failed: 1, finished_at: "2026-11-16T12:00:05+00:00" } });
  });
  await page.goto("/#nutrition/products");
  const button = page.locator("#nutritionRefreshAllButton");
  await expect(button).toHaveText("Alle aktualisieren");
  await button.click();
  await expect(button).toBeDisabled();
  await expect(button).toHaveText(/Aktualisiere [12] \/ 3/);
  await expect(page.locator("#nutritionProductStatus")).toHaveText("Alle aktualisiert: 1 ergänzt, 0 unverändert, 1 ohne EAN übersprungen, 1 fehlgeschlagen.", { timeout: 15_000 });
  await expect(button).toBeEnabled();
  await expect(button).toHaveText("Alle aktualisieren");
  expect(runs.posts).toBe(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
});

// #4913: the race week card above the diary's date row; its editor saves the plan with the receipt and its undo.
// The fixture has no race, so both routes are mocked.
test.describe("race week card", () => {
  test.use({ serviceWorkers: "block" });

  test("@responsive the card shows the plan and its editor saves it, keeping the ml, with a receipt", async ({ page }) => {
    const loading = { g_per_kg: [10, 12], target_g: [700, 840], entries: 0, entries_without_carbs: 0, carbs_g: null, fiber_g: null, fat_g: null };
    const plan = { race_date: "2027-04-25", race_name: "Hannover-Marathon", start_time: "09:30", duration_s: 12600, target_carbs_g_per_h: null, items: [{ minute: 30, product: "Gel Orange", carbs_g: 40, volume_ml: 150 }] };
    const read = {
      ok: true, race: { date: "2027-04-25", name: "Hannover-Marathon", from_calendar: true }, weight_kg: 70,
      loading: [{ ...loading, date: "2027-04-23" }, { ...loading, date: "2027-04-24" }], loading_foods: [{ name: "Reis", carbs_g: 70, fiber_g: 1, carbs_per_fiber_g: 70 }],
      pre_race_meal: { g_per_kg: [1, 4], hours_before: [4, 1], target_g: [70, 280], carbs_g: null, entries: 0, entries_without_carbs: 0 },
      plan, plan_g_per_h: 40, advised: { step: "high", low_g: 60, high_g: 120, established_max_g: 90 }, rehearsal: { status: "no_target", best_g_per_h: null, best_date: null, needed_g_per_h: null },
      // #4930: one step of a product with caffeine, one without a value.
      caffeine: {
        steps: [{ minute: -60, product: "Koffein-Gel", mg: 100 }, { minute: 30, product: "Gel Orange", mg: null }], total_mg: 100, unknown_steps: 1, mg_per_kg: 1.4, above_max: false,
        reference: { pre_mg_per_kg: 3, pre_minutes_before: 60, late_mg_per_kg: [1, 2], max_mg_per_kg: 6, efsa_single_mg: 200, efsa_day_mg: 400 },
      },
    };
    let saved = null;
    let undone = false;
    await page.route("**/api/nutrition/race-week", (route) => route.fulfill({ json: read }));
    await page.route("**/api/nutrition/race-plan", (route) => { saved = route.request().postDataJSON(); return route.fulfill({ json: { ok: true, plan, change: { id: "c1", after_hash: "h1" } } }); });
    await page.route("**/api/change-history/undo", (route) => { undone = true; return route.fulfill({ json: { ok: true } }); });
    // The diary keeps one line; the card is in the Verpflegung tab (#4984).
    await page.goto("/#nutrition/diary");
    const pointer = page.locator("#nutritionRacePointer a");
    await expect(pointer).toHaveText("Rennwoche: Hannover-Marathon→");
    await expect(page.locator("#nutritionRace [data-race-card]")).toBeHidden();
    await pointer.click();
    await expect(page).toHaveURL(/#nutrition\/fuelling$/);
    const card = page.locator("#nutritionRace [data-race-card]");
    await expect(card).toContainText("Rennwoche: Hannover-Marathon");
    await expect(card).toContainText("Gut zum Laden");
    await expect(card).toContainText("Ziel 700–840 g (10–12 g/kg bei 70 kg) · noch nichts eingetragen");
    await expect(card.locator("[data-race-caffeine]")).toHaveText("Koffein: mindestens 100 mg (1,4 mg/kg, 1 Schritt unbekannt) · −60 min 100 mg");
    await expect(card.locator("[data-race-caffeine-reference]")).toHaveText("Richtwert: 3 mg/kg etwa 60 min vor dem Start, ab 2 h spät 1–2 mg/kg; EFSA: höchstens 200 mg auf einmal, 400 mg am Tag");
    // The card stands above the long sessions.
    expect(await page.evaluate(() => document.querySelector("#nutritionRace").getBoundingClientRect().bottom <= document.querySelector("#nutritionFuellingCards").getBoundingClientRect().top)).toBe(true);
    await card.getByRole("button", { name: "Verpflegungsplan bearbeiten" }).click();
    await card.getByRole("button", { name: "+ Schritt" }).click();
    const steps = card.locator(".nutrition-race-step");
    await steps.nth(1).getByLabel("Minute").fill("90");
    await steps.nth(1).getByLabel("Produkt").fill("Iso-Getränk");
    await steps.nth(1).getByLabel("KH g").fill("45");
    await card.getByRole("button", { name: "Speichern" }).click();
    await expect(page.locator("#nutritionFuellingStatus")).toContainText("Verpflegungsplan gespeichert.");
    expect(saved).toEqual({ race_date: "2027-04-25", race_name: "Hannover-Marathon", start_time: "09:30", duration_s: 12600, target_carbs_g_per_h: null, items: [
      { minute: 30, product: "Gel Orange", volume_ml: 150, carbs_g: 40 }, { minute: 90, product: "Iso-Getränk", carbs_g: 45 }] });
    await page.locator("#nutritionFuellingStatus").getByRole("button", { name: "Rückgängig" }).click();
    await expect(page.locator("#nutritionFuellingStatus")).toHaveText("Zurückgenommen.");
    expect(undone).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
  });

  test("@responsive the editor deletes the plan only after the confirmation, with a receipt", async ({ page }) => {
    const plan = { race_date: "2027-04-25", race_name: "Hannover-Marathon", start_time: "09:30", duration_s: 12600, target_carbs_g_per_h: null, items: [{ minute: 30, product: "Gel Orange", carbs_g: 40 }] };
    const loading = { g_per_kg: [10, 12], target_g: [700, 840], entries: 0, entries_without_carbs: 0, carbs_g: null, fiber_g: null, fat_g: null };
    const read = {
      ok: true, race: { date: "2027-04-25", name: "Hannover-Marathon", from_calendar: true }, weight_kg: 70,
      loading: [{ ...loading, date: "2027-04-23" }, { ...loading, date: "2027-04-24" }], loading_foods: [],
      pre_race_meal: { g_per_kg: [1, 4], hours_before: [4, 1], target_g: [70, 280], carbs_g: null, entries: 0, entries_without_carbs: 0 },
      plan, plan_g_per_h: null, advised: { step: "high", low_g: 60, high_g: 120, established_max_g: 90 }, rehearsal: { status: "no_target", best_g_per_h: null, best_date: null, needed_g_per_h: null },
    };
    const deleted = [];
    await page.route("**/api/nutrition/race-week", (route) => route.fulfill({ json: read }));
    await page.route("**/api/nutrition/race-plan/delete", (route) => { deleted.push(route.request().postDataJSON()); return route.fulfill({ json: { ok: true, deleted: plan, change: { id: "c2", after_hash: "h2" } } }); });
    await page.goto("/#nutrition/fuelling");
    const card = page.locator("#nutritionRace [data-race-card]");
    await card.getByRole("button", { name: "Verpflegungsplan bearbeiten" }).click();
    await card.getByRole("button", { name: "Verpflegungsplan löschen" }).click();
    const dialog = page.locator("#confirmationDialog");
    await expect(dialog).toContainText("Verpflegungsplan löschen?");
    await dialog.getByRole("button", { name: "Abbrechen" }).click();
    expect(deleted).toEqual([]);
    await card.getByRole("button", { name: "Verpflegungsplan löschen" }).click();
    await dialog.getByRole("button", { name: "Löschen" }).click();
    await expect(page.locator("#nutritionFuellingStatus")).toContainText("Verpflegungsplan gelöscht.");
    await expect(page.locator("#nutritionFuellingStatus").getByRole("button", { name: "Rückgängig" })).toBeVisible();
    expect(deleted).toEqual([{ race_date: "2027-04-25" }]);
  });

  // Race morning without a connection (#4984): the tab shows the card the device stored, saying the read failed.
  test("@responsive the Verpflegung tab shows the stored race week card when the reads fail", async ({ page }) => {
    const loading = { g_per_kg: [10, 12], target_g: [700, 840], entries: 0, entries_without_carbs: 0, carbs_g: null, fiber_g: null, fat_g: null };
    const plan = { race_date: "2027-04-25", race_name: "Hannover-Marathon", start_time: "09:30", duration_s: 12600, target_carbs_g_per_h: null, items: [{ minute: 30, product: "Gel Orange", carbs_g: 40 }] };
    const read = {
      ok: true, race: { date: "2027-04-25", name: "Hannover-Marathon", from_calendar: true }, weight_kg: 70,
      loading: [{ ...loading, date: "2027-04-23" }, { ...loading, date: "2027-04-24" }], loading_foods: [],
      pre_race_meal: { g_per_kg: [1, 4], hours_before: [4, 1], target_g: [70, 280], carbs_g: null, entries: 0, entries_without_carbs: 0 },
      plan, plan_g_per_h: 40, advised: { step: "high", low_g: 60, high_g: 120, established_max_g: 90 }, rehearsal: { status: "no_target", best_g_per_h: null, best_date: null, needed_g_per_h: null },
    };
    let online = true;
    await page.route("**/api/nutrition/race-week", (route) => (online ? route.fulfill({ json: read }) : route.abort()));
    await page.route("**/api/nutrition/session-fuelling", (route) => (online ? route.fulfill({ json: { ok: true, weeks: 8, sessions: [], products: [] } }) : route.abort()));
    await page.goto("/#nutrition/fuelling");
    await expect(page.locator("#nutritionRace [data-race-card]")).toContainText("Rennwoche: Hannover-Marathon");
    await expect(page.locator("#nutritionFuellingCards")).toHaveText("Keine langen Einheiten in den letzten 8 Wochen.");
    await expect.poll(() => page.evaluate(() => readViewCache("/api/nutrition/race-week") !== null && readViewCache("/api/nutrition/session-fuelling") !== null)).toBe(true);
    online = false;
    await page.reload();
    await expect(page.locator("#nutritionRace [data-race-card]")).toContainText("Rennwoche: Hannover-Marathon");
    await expect(page.locator("#nutritionRace [data-race-card]")).toContainText("Gel Orange");
    await expect(page.locator("#nutritionFuellingStatus")).toContainText("Gespeicherter Stand. Aktualisierung fehlgeschlagen");
  });
});
