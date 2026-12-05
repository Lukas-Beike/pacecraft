// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");
const { waitForSettledState } = require("./helpers/settled-state");
const { openProductSection, saveManualProduct } = require("./helpers/nutrition");

test("@responsive nutrition diary keeps saved meals in Produkte and preserves confirmed consumption", async ({ page }) => {
  const showNutrition = async (route) => {
    await page.evaluate((nextRoute) => AppRouter.navigate(nextRoute, { historyMode: "push" }), route);
    await expect(page.locator("#nutritionStatus")).not.toContainText("wird geladen");
  };
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("#nutritionStatus")).not.toContainText("wird geladen");
  await expect(page.locator("#nutritionEntries .nutrition-card")).toHaveCount(0);
  const send = async (text) => {
    await page.locator('a[href="#coach"]:visible').first().click();
    await page.locator("#messageInput").fill(text);
    await page.locator("#sendButton").click();
    await expect.poll(() => page.evaluate(() => !state.busy && !state.chatServerOperationId && !state.chatRequest)).toBe(true);
  };
  await send("E2E nutrition: confirm meal");
  // Saved directly with a receipt, no approval card (#2339).
  await expect(page.locator("#coachActionReview")).toBeHidden();
  await expect(page.locator("#messages .message.assistant .message-changes").last()).toContainText("Mahlzeitvorlage gespeichert");
  await showNutrition("nutrition/diary");
  await expect(page.locator('[data-nutrition-segment="diary"]')).toHaveAttribute("aria-current", "page");
  await page.locator('[data-nutrition-segment="diary"]').click();
  await expect(page.locator("#nutritionEntries .nutrition-card")).toHaveCount(0);
  await send("E2E nutrition: half portion");
  await showNutrition("nutrition/diary");
  await expect(page.locator("#nutritionEntries .nutrition-card")).toHaveCount(1);
  await expect(page.locator("#nutritionTotals")).toContainText("200 kcal");
  await send("E2E nutrition: update meal");
  // Saved directly with a receipt, no approval card (#2339).
  await expect(page.locator("#coachActionReview")).toBeHidden();
  await expect(page.locator("#messages .message.assistant .message-changes").last()).toContainText("Mahlzeitvorlage gespeichert");
  await send("E2E nutrition: delete meal");
  await showNutrition("nutrition/diary");
  await expect(page.locator("#nutritionTotals")).toContainText("200 kcal");
  await page.locator("#nutritionPrevious").click();
  await expect(page.locator("#nutritionEntries .nutrition-card")).toHaveCount(0);
  await page.locator("#nutritionToday").click();
  await expect(page.locator("#nutritionEntries .nutrition-card")).toHaveCount(1);
  await page.evaluate(() => { document.querySelector("#messageInput").value = "Existing draft"; });
  await expect(page.locator("#messageInput")).toHaveValue("Existing draft");
  await page.evaluate(() => { document.querySelector("#messageInput").value = ""; });
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#nutritionTotals")).toContainText("200 kcal");
  await send("E2E nutrition: database oats");
  await showNutrition("nutrition/diary");
  const databaseCard = page.locator("#nutritionEntries .nutrition-card").filter({ hasText: "50 g Haferflocken" });
  await expect(databaseCard).toContainText("174 kcal");
  await expect(databaseCard).toContainText("Datenbankberechnung");
  // #4037: the card names the source short; the full citation stays in the stored basis.
  await expect(databaseCard).toContainText("BLS: Hafer Flocken");
  await expect(databaseCard).not.toContainText("Max Rubner-Institut");
  await expect(databaseCard).toContainText("50 g (Basis 100 g)");
  await page.reload();
  await expect(databaseCard).toContainText("174 kcal");
  await expect(databaseCard).toContainText("Datenbankberechnung");
  await send("E2E nutrition: confirm database meal");
  // Saved directly with a receipt, no approval card (#2339).
  await expect(page.locator("#coachActionReview")).toBeHidden();
  await expect(page.locator("#messages .message.assistant .message-changes").last()).toContainText("Mahlzeitvorlage gespeichert");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("@responsive a product extends an existing Coach draft with its amount", async ({ page }) => {
  const productName = `Fixture Whey ${Date.now()}`;
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  await saveManualProduct(page, { name: productName, kcal: "380", protein_g: "72", basis_amount: "100", basis_unit: "g" });
  await expect(page.locator("#nutritionProductStatus")).toContainText("lokal gespeichert");
  await page.reload();
  const cards = await openProductSection(page, "all");
  const card = cards.filter({ hasText: productName });
  await page.evaluate(() => {
    const input = document.querySelector("#messageInput");
    input.value = "Bestehender Entwurf";
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await card.getByRole("button", { name: "Verwenden" }).click();
  await page.locator("#nutritionProductUseAmount").fill("25");
  // Each action names where the product goes (#4037).
  await expect(page.locator("#nutritionProductUseDialog").getByRole("button")).toHaveText(["Abbrechen", "In Coach-Nachricht einfügen", "Ins Tagebuch eintragen"]);
  await expect(page.locator("#nutritionProductUseDialog").getByLabel("Eintragen in")).toBeVisible();
  await page.locator("#nutritionProductUseCoach").click();
  await expect.poll(() => page.locator("#messageInput").evaluate((input) => input.value)).toMatch(/^Bestehender Entwurf\nDazu 25 g \(Produkt-ID: /);
});

test("@responsive composite meal shows immutable ingredient snapshots and provenance", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  const initialEntries = await page.evaluate(async () => (await api("/api/nutrition/day")).entry_count);
  await page.goto("/#coach");
  await page.locator("#messageInput").fill("E2E nutrition: mixed meal");
  await page.locator("#sendButton").click();
  await expect.poll(() => page.evaluate(() => !state.busy && !state.chatServerOperationId && !state.chatRequest)).toBe(true);
  await expect.poll(() => page.evaluate(async () => (await api("/api/nutrition/day")).entry_count)).toBe(initialEntries + 1);
  await page.goto("/#nutrition/diary");
  const card = page.locator("#nutritionEntries .nutrition-card").filter({ hasText: "Mixed meal" });
  await expect(card).toHaveCount(1);
  await expect(card).toContainText("kcal");
  await expect(card).not.toContainText("Zusammengesetztes Essen");
  await expect(card).not.toContainText("Herkunft je Zutat");
  await expect(card).not.toContainText("· Lokal");
  await card.locator("summary").click();
  await expect(card).toContainText("Synthetic whey");
  await expect(card).toContainText("Max Rubner-Institut");
  await expect(card).toContainText("Hafer Flocken");
  await expect(card).toContainText("Verpackungsangabe");
  await expect(card).toContainText("Creatine");
  await expect(card.locator("img")).toHaveCount(0);
  await page.reload();
  await expect(page.locator("#nutritionEntries .nutrition-card").filter({ hasText: "Mixed meal" })).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  // The Coach receipt undoes the logged meal directly.
  await page.goto("/#coach");
  const receipt = page.locator("#messages .message.assistant .message-changes").last();
  await expect(receipt).toContainText("Ernährungseintrag");
  const undoButton = receipt.getByRole("button", { name: "Rückgängig" });
  await expect(undoButton).toBeVisible();
  // A startup load that began before the undo would redraw the receipt from older messages.
  await waitForSettledState(page);
  await undoButton.click();
  const [undo] = await Promise.all([
    page.waitForResponse((response) => response.url().includes("/api/change-history/undo-turn")),
    page.locator("#confirmationDialogAccept").click(),
  ]);
  expect(undo.status(), await undo.text()).toBe(200);
  // The HTTP answer only starts the update; the receipt itself shows the undone state.
  await expect(receipt).toContainText("Zurückgenommen");
  await expect(receipt.getByRole("button", { name: "Rückgängig" })).toHaveCount(0);
  await expect.poll(() => page.evaluate(async () => (await api("/api/nutrition/day")).entry_count)).toBe(initialEntries);
});
