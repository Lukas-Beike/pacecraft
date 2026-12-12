const { test, expect } = require("@playwright/test");

// #4915: the installed app's shortcuts start on their screen and open the matching sheet once; the
// manifest lists them and the URL is clean afterwards.
test("the manifest lists the capture shortcuts", async ({ request }) => {
  const manifest = await (await request.get("/manifest.webmanifest")).json();
  expect(manifest.shortcuts.map((shortcut) => shortcut.short_name)).toEqual(["Mahlzeit", "Gewicht", "Barcode"]);
});

const SHORTCUTS = [
  ["meal", "#nutrition/diary", "#nutritionTemplateDialog", "Mahlzeit hinzufügen"],
  ["weight", "#nutrition/body", "#weightDialog", "Gewicht eintragen"],
  ["barcode", "#nutrition/products", "#nutritionBarcodeDialog", "Barcode scannen"],
];

for (const [name, hash, dialog, title] of SHORTCUTS) {
  test(`@responsive the ${name} shortcut opens its screen and sheet once`, async ({ page }) => {
    await page.goto(`/?capture=${name}${hash}`);
    await expect(page.locator(dialog)).toBeVisible();
    await expect(page.locator(dialog)).toContainText(title);
    await expect(page.locator("#appShell")).toBeVisible();
    expect(await page.evaluate(() => ({ search: location.search, hash: location.hash }))).toEqual({ search: "", hash });
    // A reload starts without the sheet: the shortcut was taken from the URL.
    await page.reload();
    await expect(page.locator("#appShell")).toBeVisible();
    await expect(page.locator(dialog)).toBeHidden();
  });
}

test("an unknown shortcut opens the start screen only", async ({ page }) => {
  await page.goto("/?capture=other#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("dialog[open]")).toHaveCount(0);
  expect(await page.evaluate(() => location.search)).toBe("");
});
