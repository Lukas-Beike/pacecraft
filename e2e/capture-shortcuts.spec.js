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

// The stored view shows before the session check; an expired session must not open the sheet behind the login (Gitar on #4918).
test("@responsive a shortcut waits for the session: no sheet opens behind the login", async ({ page }) => {
  await page.goto("/#nutrition/body");
  await expect.poll(() => page.evaluate(() => Boolean(state.data) && state.loadPromise === null)).toBe(true);
  await page.evaluate(() => saveStateSnapshot());
  await page.route("**/api/auth/status", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ authenticated: false }) }));
  await page.goto("/?capture=weight#nutrition/body");
  await expect(page.locator("#loginDialog")).toBeVisible();
  await expect(page.locator("#weightDialog")).toBeHidden();
});

test("an unknown shortcut opens the start screen only", async ({ page }) => {
  await page.goto("/?capture=other#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("dialog[open]")).toHaveCount(0);
  expect(await page.evaluate(() => location.search)).toBe("");
});
