const { test, expect } = require("@playwright/test");

test("@responsive view refresh targets its active area and ignores stale views", async ({ page }) => {
  const posts = [];
  const broadRefreshes = [];
  let releaseRefresh;
  let holdNutritionRefresh = false;
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (request.method() === "POST" && (url.pathname.startsWith("/api/sync") || url.pathname === "/api/nutrition/sync")) broadRefreshes.push(url.pathname);
  });
  await page.route("**/api/nutrition/refresh", async (route) => {
    posts.push({ path: "/api/nutrition/refresh", body: route.request().postDataJSON() });
    if (holdNutritionRefresh) await new Promise((resolve) => { releaseRefresh = resolve; });
    await route.fulfill({ json: { status: "partial" } });
  });

  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.locator("#nutritionDate").fill("2026-10-19");
  await page.locator("#nutritionDate").dispatchEvent("change");
  const nutritionRefresh = page.locator("#nutritionRefreshButton");
  await expect(nutritionRefresh).toHaveAttribute("aria-label", "Ernährung aktualisieren: Tagebuch");
  const refreshBox = await nutritionRefresh.boundingBox();
  expect(refreshBox.width).toBeGreaterThanOrEqual(44);
  expect(refreshBox.height).toBeGreaterThanOrEqual(44);
  await nutritionRefresh.click();
  await expect(page.locator("#nutritionRefreshStatus")).toHaveText("Teilweise aktualisiert.");

  await page.evaluate(() => AppRouter.navigate("nutrition/week", { historyMode: "none" }));
  await page.getByRole("button", { name: "6 Monate", exact: true }).click();
  await expect(nutritionRefresh).toHaveAttribute("aria-label", "Ernährung aktualisieren: Verlauf, 6 Monate");
  holdNutritionRefresh = true;
  releaseRefresh = null;
  await nutritionRefresh.click();
  await expect.poll(() => typeof releaseRefresh).toBe("function");
  expect(posts.filter((post) => post.path === "/api/nutrition/refresh")).toHaveLength(2);
  await page.getByRole("button", { name: "4 Wochen", exact: true }).click();
  releaseRefresh();
  await expect(nutritionRefresh).toBeEnabled();
  await expect(page.locator("#nutritionRefreshStatus")).toBeEmpty();

  holdNutritionRefresh = true;
  releaseRefresh = null;
  await nutritionRefresh.click();
  await expect.poll(() => typeof releaseRefresh).toBe("function");
  expect(posts.filter((post) => post.path === "/api/nutrition/refresh")).toHaveLength(3);
  await page.evaluate(() => AppRouter.navigate("more/app", { historyMode: "none" }));
  releaseRefresh();
  await expect(nutritionRefresh).toBeEnabled();
  await expect(page.locator("#settingsPanel")).toHaveClass(/active/);
  await expect(page.locator("#nutritionRefreshStatus")).toBeEmpty();

  expect(posts).toEqual([
    { path: "/api/nutrition/refresh", body: { area: "diary", date: "2026-10-19" } },
    { path: "/api/nutrition/refresh", body: { area: "week", days: 182 } },
    { path: "/api/nutrition/refresh", body: { area: "week", days: 28 } },
  ]);
  expect(broadRefreshes).toEqual([]);
});

