const { test, expect } = require("@playwright/test");
const { openCredentials } = require("./helpers/connections");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

// The credential PUT is mocked: no value is stored and no provider is contacted.
// Changing the OpenAI base URL, the Coach's card, is checked in coach-connections.spec.js.

test("@responsive a wrong app password shows the server message", async ({ page }) => {
  await page.route("**/api/settings/credentials", (route) => route.fulfill({
    status: 403,
    json: { error: "Das App-Passwort fehlt oder ist falsch. Es wurde nichts geändert." },
  }));
  await openCredentials(page, "wahoo");
  await page.locator("#cred-wahoo_client_id").fill("fixture-client");
  await expect(page.locator("#cred-password-row-wahoo")).toBeVisible();
  await page.locator("#cred-app_password-wahoo").fill("wrong-password");
  await page.locator("#cred-submit-wahoo").click();
  await expect(page.locator("#cred-error-wahoo")).toContainText("App-Passwort");
  await expect(page.locator("#cred-app_password-wahoo")).toHaveValue("");
  await expect(page.locator("#cred-submit-wahoo")).toHaveText("Speichern");
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
