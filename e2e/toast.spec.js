const { test, expect } = require("@playwright/test");

async function toastContrast(page) {
  return page.locator("#toast").evaluate((node) => {
    const parse = (value) => value.match(/[\d.]+/g).slice(0, 3).map(Number).map((channel) => {
      const normalized = channel / 255;
      return normalized <= 0.04045 ? normalized / 12.92 : ((normalized + 0.055) / 1.055) ** 2.4;
    });
    const luminance = (rgb) => 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
    const style = getComputedStyle(node);
    const foreground = luminance(parse(style.color));
    const background = luminance(parse(style.backgroundColor));
    return (Math.max(foreground, background) + 0.05) / (Math.min(foreground, background) + 0.05);
  });
}

test("@responsive error toasts are readable, dismissible and stay above the bottom navigation", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => !state.loadPromise)).toBe(true);
  await expect(page.locator("#nutritionPanel")).toHaveClass(/active/);

  await page.evaluate(() => toast("Testfehler", true));
  const toastNode = page.locator("#toast");
  const close = toastNode.locator(".toast-close");
  await expect(toastNode).toHaveClass(/show/);
  await expect(toastNode).toHaveCSS("opacity", "1");
  await expect(close).toBeVisible();
  await expect(close).toHaveAccessibleName("Meldung schließen");

  for (const theme of ["dark", "light"]) {
    await page.evaluate((selectedTheme) => { document.documentElement.dataset.theme = selectedTheme; }, theme);
    expect(await toastContrast(page), `${theme} error toast contrast`).toBeGreaterThanOrEqual(4.5);
  }

  // Under 1100 px the floating bar sits at the bottom edge; the toast stays above it.
  const bar = page.locator(".bottom-nav");
  if (await bar.isVisible()) {
    const toastBox = await toastNode.boundingBox();
    const barBox = await bar.boundingBox();
    expect(toastBox.y + toastBox.height).toBeLessThanOrEqual(barBox.y + 1);
  }

  // The geometry checks can outlast the 8 s error lifetime on a slow runner, so dismiss a freshly shown toast.
  await page.evaluate(() => toast("Testfehler", true));
  await expect(close).toBeVisible();
  await close.click();
  await expect(toastNode).not.toHaveClass(/show/);

  await page.evaluate(() => toast("Normale Meldung"));
  await expect(toastNode).toHaveClass(/show/);
  await expect(toastNode.locator(".toast-close")).toHaveCount(0);
});
