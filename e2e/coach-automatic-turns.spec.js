// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");
const { openMore } = require("./helpers/navigation");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

test("@responsive the automatic morning check-in is an opt-in switch under App that the server keeps (#4274)", async ({ page }) => {
  await openMore(page, "app");
  const toggle = page.getByRole("checkbox", { name: "Morgen-Check-in automatisch" });
  await expect(toggle).toBeVisible();
  await expect(toggle).not.toBeChecked();
  const saved = page.waitForResponse((response) => response.url().endsWith("/api/settings/automatic-turns") && response.request().method() === "PUT");
  await toggle.check();
  expect((await (await saved).json()).morning).toBe(true);
  await page.reload();
  await page.waitForFunction(() => state.initialStateLoaded);
  await expect(toggle).toBeChecked();
  // A refused save puts the switch back.
  await page.route("**/api/settings/automatic-turns", (route) => route.fulfill({ status: 400, contentType: "application/json", body: JSON.stringify({ error: "Unbekannte automatische Coach-Einstellung." }) }));
  await toggle.click();
  await expect(toggle).toBeChecked();
  await expect(toggle).toBeEnabled();
  await page.unroute("**/api/settings/automatic-turns");
  // The fixture is shared: switch it off again.
  const reset = page.waitForResponse((response) => response.url().endsWith("/api/settings/automatic-turns") && response.request().method() === "PUT");
  await toggle.uncheck();
  expect((await (await reset).json()).morning).toBe(false);
  await expect(toggle).not.toBeChecked();
});

test("@responsive the session analysis switch shows its sports with running and cycling preselected (#4275)", async ({ page }) => {
  await openMore(page, "app");
  const toggle = page.getByRole("checkbox", { name: "Einheiten automatisch analysieren" });
  const sports = page.locator("#coachAutomaticSports");
  await expect(toggle).not.toBeChecked();
  await expect(sports).toBeHidden();
  const saves = () => page.waitForResponse((response) => response.url().endsWith("/api/settings/automatic-turns") && response.request().method() === "PUT");
  let saved = saves();
  await toggle.check();
  await saved;
  await expect(sports).toBeVisible();
  for (const [name, checked] of [["Laufen", true], ["Radfahren", true], ["Kraft", false], ["Sonstiges", false]]) {
    const box = sports.getByRole("checkbox", { name });
    if (checked) await expect(box).toBeChecked();
    else await expect(box).not.toBeChecked();
  }
  saved = saves();
  await sports.getByRole("checkbox", { name: "Radfahren" }).uncheck();
  expect((await (await saved).json()).sports).toEqual({ run: true, ride: false, strength: false, other: false });
  await page.reload();
  await page.waitForFunction(() => state.initialStateLoaded);
  await expect(sports.getByRole("checkbox", { name: "Radfahren" })).not.toBeChecked();
  // The fixture is shared: restore the defaults.
  saved = saves();
  await sports.getByRole("checkbox", { name: "Radfahren" }).check();
  await saved;
  saved = saves();
  await toggle.uncheck();
  expect(await (await saved).json()).toEqual({ morning: false, sessions: false, sports: { run: true, ride: true, strength: false, other: false } });
  await expect(sports).toBeHidden();
});
