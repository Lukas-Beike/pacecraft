const { test, expect } = require("@playwright/test");
const AxeBuilder = require("@axe-core/playwright").default;
const { expandConnections } = require("./helpers/connections");
const { expectMoreSegmentsFit, openMore } = require("./helpers/navigation");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

// #1788: touch-friendly sports chips, text status per connection, structured profile.

test("@responsive sports are toggle chips of at least 44 px and need no hint", async ({ page }) => {
  await openMore(page, "profile");
  // Every profile section starts closed (#2262).
  await page.locator("#profileForm > details.profile-section").first().locator(":scope > summary").click();
  const chips = page.locator("#profileForm .chip-field .chip");
  await expect(chips).toHaveCount(4);
  for (const chip of await chips.all()) expect((await chip.locator("span").boundingBox()).height).toBeGreaterThanOrEqual(44);
  await expect(page.locator("#profileForm")).not.toContainText("Strg");
  const running = chips.filter({ hasText: "Laufen" });
  const box = running.locator("input");
  const before = await box.isChecked();
  await running.click();
  expect(await box.isChecked()).toBe(!before);
  await expect(page.locator("#profileDirtyIndicator")).toBeVisible();
  // H-201: leaving the dirty profile for another "Mehr" segment asks first.
  await page.evaluate(() => { location.hash = "#more/connections"; });
  await expect(page.locator("#confirmationDialog")).toBeVisible();
  await page.locator("#confirmationDialogCancel").click();
  await expect(page.locator("#profilePanel")).toBeVisible();
  await expect(page).toHaveURL(/#more\/profile$/);
  expect(await box.isChecked()).toBe(!before);
  const saved = page.waitForResponse((response) => response.url().endsWith("/api/profile") && response.request().method() === "PUT");
  await page.getByRole("button", { name: "Profil speichern" }).click();
  const request = (await saved).request().postDataJSON();
  expect(request.sports.includes("Running")).toBe(!before);
  await expect(page.locator(".save-bar")).toBeHidden();
  await expect(page.locator("#profileDirtyIndicator")).toBeHidden();
});

test("@responsive the profile has two closed summarised sections and a save bar that stays in view", async ({ page }) => {
  await openMore(page, "profile");
  const sections = page.locator("#profileForm > details.profile-section");
  await expect(sections).toHaveCount(2);
  // Quellen & Coach is dissolved: the Schlafziel and the Coaching-Stil sit in Person (#4649).
  await expect(page.locator("#profileSourcesSummary")).toHaveCount(0);
  await expect(sections.first().locator('[name="sleep_target_hours"], [name="coaching_style"]')).toHaveCount(2);
  // Training, zones, equipment, weather location and planned bedtime are gone from the profile.
  await expect(page.locator('#profileForm [name="training_model"], #profileForm [name="weather_location"], #profileForm [name="planned_bedtime"], #zoneSettings')).toHaveCount(0);
  // Every section starts closed (#2262).
  for (const section of await sections.all()) await expect(section).not.toHaveAttribute("open", "");
  for (const summary of await sections.locator("> summary .collapsible-summary-meta").all()) expect((await summary.textContent()).trim()).not.toBe("");
  await sections.evaluateAll((nodes) => nodes.forEach((node) => { node.open = true; }));
  await page.locator("#profileForm").getByLabel("Name", { exact: true }).fill("Fixture Athlete");
  await page.evaluate(() => window.scrollTo(0, 0));
  const bar = page.locator(".save-bar");
  await expect(bar).toBeInViewport({ ratio: 1 });
  await expect(page.locator("#profileDirtyIndicator")).toHaveText("Ungespeichert");
  const barBox = await bar.boundingBox();
  const nav = page.locator(".bottom-nav");
  if (await nav.isVisible()) expect(barBox.y + barBox.height).toBeLessThanOrEqual((await nav.boundingBox()).y);
  for (const textarea of await page.locator("#profileForm textarea:visible").all()) {
    expect(await textarea.evaluate((node) => getComputedStyle(node).resize)).toBe("none");
  }
});

test("@responsive a closed profile section opens when it holds the invalid value", async ({ page }) => {
  await openMore(page, "profile");
  const person = page.locator("#profileForm > details.profile-section").first();
  await expect(person).not.toHaveAttribute("open", "");
  // The save bar appears with a change the field itself reports.
  await person.evaluate((node) => {
    const field = node.querySelector('[name="sleep_target_hours"]');
    field.value = "99";
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await page.getByRole("button", { name: "Profil speichern" }).click();
  await expect(person).toHaveAttribute("open", "");
});

test("@responsive Mehr keeps its title and shows the active area and fits all four items without scrolling", async ({ page }) => {
  await expectMoreSegmentsFit(page, 4);
});

test("@responsive the five connections start collapsed and name their status in words", async ({ page }) => {
  await openMore(page, "connections");
  const cards = page.locator(".connection-cards > details.connection-card");
  await expect(cards.locator("summary strong")).toHaveText(["Garmin", "Wahoo", "Intervals.icu", "MCP", "Yazio"]);
  await expect(page.locator(".connection-card[open]")).toHaveCount(0);
  for (const card of await cards.all()) await expect(card.locator(".connection-card-body")).toBeHidden();
  const chips = cards.locator("summary .connection-chip");
  await expect(chips).toHaveCount(5);
  await expect(page.locator(".connection-cards .connection-chip:not([data-state])")).toHaveCount(0);
  for (const chip of await chips.all()) expect(["Verbunden", "Nicht eingerichtet", "Fehler", "Nicht geprüft"]).toContain((await chip.textContent()).trim());
  await expect(page.locator("#providerCredentials, #providerFreshnessTimeline, #connectionsSummary")).toHaveCount(0);
  await expandConnections(page, ["garmin"]);
  const lines = page.locator("#garminSourceLines li");
  // The fixture's Garmin is not set up: its chip says so and no line repeats it (#3936 M-03).
  await expect(page.locator("#garminConnectionStatus")).toHaveText("Nicht eingerichtet");
  await expect(lines).toHaveCount(0);
});

test("@responsive an open card holds only its own provider's status, access, settings and actions", async ({ page }) => {
  await openMore(page, "connections");
  await expandConnections(page, ["garmin"]);
  const garmin = page.locator("#connection-garmin");
  for (const selector of ["#garminSourceLines", "#freshness-garmin", "#garmin-connection-status", "#cred-garmin_personal_api_key", "#cred-garmin_personal_api_key_expires", "#garminSyncButton", "[data-check-button='garmin']"]) {
    await expect(garmin.locator(selector)).toHaveCount(1);
  }
  await expect(garmin.locator("[id*='wahoo'], [id*='intervals_'], [id*='yazio']")).toHaveCount(0);
  await expect(page.locator("#connection-wahoo .connection-card-body")).toBeHidden();
  await expandConnections(page, ["wahoo"]);
  await expect(page.locator(".connection-card[open]")).toHaveCount(2);
});

test("@responsive collapsible sections share one chevron and the page passes the contrast check", async ({ page }) => {
  await openMore(page, "connections");
  const summary = page.locator("#connection-garmin > summary");
  expect(await summary.evaluate((node) => getComputedStyle(node, "::after").content)).not.toBe("none");
  expect(await summary.evaluate((node) => getComputedStyle(node).listStyleType)).toBe("none");
  await expandConnections(page);
  for (const segment of ["connections", "profile"]) {
    await page.evaluate(async (target) => { await AppRouter.navigate(`more/${target}`, { historyMode: "replace" }); }, segment);
    const results = await new AxeBuilder({ page }).include(".panel.active").withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(results.violations, `${segment} accessibility violations`).toEqual([]);
  }
});

