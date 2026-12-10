const { test, expect } = require("@playwright/test");

// P3 polish of the 2026-11 UX review (#1790).

test.describe("login", () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  test("names the app, shows the password on demand and marks a rejected one @responsive", async ({ page }) => {
    await page.goto("/");
    const dialog = page.locator("#loginDialog");
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText("Pacecraft");
    const input = page.getByLabel("Passwort", { exact: true });
    await expect(input).toHaveAttribute("type", "password");
    await dialog.getByRole("button", { name: "Anzeigen", exact: true }).click();
    await expect(input).toHaveAttribute("type", "text");
    await dialog.getByRole("button", { name: "Verbergen", exact: true }).click();
    await expect(input).toHaveAttribute("type", "password");
    await expect(input).not.toHaveAttribute("aria-invalid", "true");
    await input.fill("wrong-password-123");
    await dialog.getByRole("button", { name: "Anmelden", exact: true }).click();
    await expect(page.locator("#loginError")).not.toBeEmpty();
    await expect(input).toHaveAttribute("aria-invalid", "true");
    // The border takes the theme's danger colour once its transition has run.
    await expect(async () => {
      const [border, danger] = await input.evaluate((element) => {
        const probe = document.createElement("i");
        probe.style.color = "var(--danger)";
        document.body.append(probe);
        const color = getComputedStyle(probe).color;
        probe.remove();
        return [getComputedStyle(element).borderTopColor, color];
      });
      expect(border).toBe(danger);
    }).toPass();
  });
});

test.describe("with demo data", () => {
  test.beforeEach(async ({ request }) => {
    expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  });

test("body charts space their ticks evenly; a single series does not repeat its title @responsive", async ({ page }) => {
  await page.goto("/#nutrition/body");
  await expect(page.locator("#appShell")).toBeVisible();
  const weekly = page.locator("#bodyAnalysisCharts .analysis-chart-card:has(svg[data-wide-plot], svg)").first();
  await expect(weekly.locator(".analysis-tick-mark").first()).toBeAttached();
  const positions = await weekly.locator(".analysis-date-tick").evaluateAll((labels) => labels.map((label) => Number(label.getAttribute("x"))));
  expect(positions.length).toBeGreaterThanOrEqual(3);
  const gaps = positions.slice(1).map((value, index) => value - positions[index]);
  for (const gap of gaps) expect(Math.abs(gap - gaps[0])).toBeLessThan(1.5);

  // Edit icons are svgs too (skinfolds, body fat #3252); charts are named by their metric. Body
  // fat and weight have one series each, also with the fixture's entered weigh-in (#3464).
  const bodyFat = page.locator("#bodyAnalysisCharts [data-body-metric='body_fat_pct']");
  await expect(bodyFat.locator(".analysis-chart-legend")).toHaveCount(0);
  await expect(bodyFat.getByRole("button", { name: "Körperfett: Informationen" })).toBeVisible();
  const weight = page.locator("#bodyAnalysisCharts [data-body-metric='weight_kg']");
  await expect(weight.getByRole("button", { name: "Gewicht: Informationen" })).toBeVisible();
  await expect(weight.locator(".analysis-chart-legend")).toHaveCount(0);
});

test("a meal shows its source only when it differs from the default @responsive", async ({ page }) => {
  // #2709: the fixture seeds meals once per run, up to the day it ran; read after local midnight,
  // the server's today is empty. The day before today always holds seeded meals.
  await page.goto("/#nutrition/diary");
  const date = page.locator("#nutritionDate");
  await expect(date).not.toHaveValue("");
  const today = await date.inputValue();
  await page.getByRole("button", { name: "Vorheriger Tag" }).click();
  await expect(date).not.toHaveValue(today);
  await expect(page.locator("#nutritionEntries .nutrition-card").first()).toBeVisible();
  await expect(page.locator("#nutritionEntries")).not.toContainText("Manuelle Angabe");
});
});
