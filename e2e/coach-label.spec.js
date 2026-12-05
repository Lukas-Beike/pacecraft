// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");

test("@responsive the label photo button shares its row with the manual entry at the same width", async ({ page }) => {
  expect((await page.request.get("/api/fixture/demo")).ok()).toBe(true);
  await page.goto("/#nutrition/products");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("#nutritionBarcodeButton")).toBeVisible({ timeout: 30_000 });
  const actions = page.locator(".nutrition-tools > .nutrition-actions");
  await expect(actions.locator(".push-button")).toHaveCount(1);
  const widths = await actions.locator("button").evaluateAll((nodes) => nodes.map((node) => Math.round(node.getBoundingClientRect().width)));
  expect(widths[1]).toBe(widths[2]);
  expect(widths[0]).toBeGreaterThan(widths[1]);
  await expect(page.getByText("Nährwerttabelle auswählen", { exact: true })).toHaveCount(0);
});

test("@responsive packaging extraction requires editable basis values before explicit local save", async ({ page }) => {
  const onePixel = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64");
  let savedPayload;
  let extractionPayload;
  await page.route("**/api/nutrition/products**", async (route) => {
    const request = route.request();
    if (request.method() === "GET") return route.fulfill({ json: { ok: true, products: [] } });
    savedPayload = request.postDataJSON();
    return route.fulfill({ json: { ok: true, product: { ...savedPayload, id: "product-photo-1", local: true } } });
  });
  await page.route("**/api/nutrition/products/extract", async (route) => {
    extractionPayload = route.request().postDataJSON();
    return route.fulfill({ json: {
      ok: true,
      candidate: { name: "Foto Protein", kcal: 180, protein_g: 30, carbs_g: null, fat_g: null },
      provenance: { kind: "packaging_label", requires_confirmation: true },
    } });
  });
  await page.goto("/#nutrition/products");
  const chooser = page.waitForEvent("filechooser");
  await page.locator("#nutritionLabelButton").click();
  await (await chooser).setFiles({ name: "label.jpg", mimeType: "image/jpg", buffer: onePixel });
  await expect.poll(() => extractionPayload?.image_data_url).toMatch(/^data:image\/jpeg;base64,/);
  const editor = page.locator("#nutritionExtraction");
  await expect(editor).toBeVisible();
  await expect(editor.locator('[name="basis_amount"]')).toHaveValue("");
  await expect(editor.locator('[name="basis_unit"]')).toHaveValue("");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => savedPayload).toBeUndefined();
  await editor.locator('[name="basis_amount"]').fill("100");
  await editor.locator('[name="basis_unit"]').selectOption("g");
  await editor.getByRole("button", { name: "Produkt lokal speichern" }).click();
  await expect.poll(() => savedPayload?.name).toBe("Foto Protein");
  expect(savedPayload.source).toBe("packaging_label");
  expect(savedPayload.provenance.kind).toBe("packaging_label");
});
