"use strict";

const { expect } = require("@playwright/test");

const productSection = (page, key) => page.locator(`#nutritionProducts details[data-section="${key}"]`);

// Opens a product section and returns its cards.
async function openProductSection(page, key) {
  const section = productSection(page, key);
  await expect(section).toBeAttached();
  if (!await section.evaluate((node) => node.open)) await section.locator("summary").click();
  await expect(section).toHaveAttribute("open", "");
  return section.locator(".nutrition-product-card");
}

// Enters a product by hand in Ernährung › Produkte (the page is open) and saves it locally; returns the editor.
async function saveManualProduct(page, fields) {
  await page.locator("#nutritionProductManual").click();
  const editor = page.locator("#nutritionExtraction");
  await expect(editor).toBeVisible();
  for (const [name, value] of Object.entries(fields)) {
    if (name === "basis_unit") await editor.locator('[name="basis_unit"]').selectOption(value);
    else await editor.locator(`[name="${name}"]`).fill(value);
  }
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  return editor;
}

module.exports = { productSection, openProductSection, saveManualProduct };
