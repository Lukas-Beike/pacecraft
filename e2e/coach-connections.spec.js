// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");
const { expandConnections, openCredentials } = require("./helpers/connections");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

// The credential PUT is mocked: no value is stored and no provider is contacted.

test("@responsive changing the OpenAI base URL asks for the app password", async ({ page }) => {
  const bodies = [];
  await page.route("**/api/settings/credentials", (route) => {
    bodies.push(JSON.parse(route.request().postData()));
    return route.fulfill({ json: { fields: {} } });
  });
  await openCredentials(page, "openai");
  const passwordRow = page.locator("#cred-password-row-openai");
  await expect(passwordRow).toBeHidden();

  await page.locator("#cred-openai_api_key").fill("sk-fixture-key");
  await expect(passwordRow).toBeHidden();

  await page.locator("#cred-openai_base_url").fill("https://proxy.example.test/v1");
  await expect(passwordRow).toBeVisible();
  await page.locator("#cred-submit-openai").click();
  await expect(page.locator("#cred-error-openai")).toHaveText("Bitte das App-Passwort eingeben.");
  expect(bodies).toEqual([]);

  await page.locator("#cred-app_password-openai").fill("fixture-app-password");
  await page.locator("#cred-submit-openai").click();
  await expect.poll(() => bodies.length).toBe(1);
  expect(bodies[0]).toEqual({
    openai_api_key: "sk-fixture-key",
    openai_base_url: "https://proxy.example.test/v1",
    app_password: "fixture-app-password",
  });
  await expect(page.locator("#cred-app_password-openai")).toHaveValue("");
  await expect(passwordRow).toBeHidden();
  await expect(page.locator("#cred-submit-openai")).toHaveText("Speichern");
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("@responsive the OpenAI card runs an explicit check and keeps it separate from sync labels", async ({ page }, testInfo) => {
  const providers = { openai: { status: "unchecked", checked_at: null } };
  const checks = [];
  await page.route("**/api/providers/connections", (route) => route.fulfill({ json: { providers } }));
  await page.route("**/api/providers/*/check", (route) => {
    checks.push(route.request().url().split("/").at(-2));
    providers.openai = { status: "success", checked_at: "2026-01-01T12:00:00Z" };
    return route.fulfill({ json: providers.openai });
  });
  await page.goto("/#more/connections");
  await expect(page.locator("#appShell")).toBeVisible();
  await expandConnections(page, ["openai"]);
  const result = page.locator('[data-check-result="openai"]');
  await expect(result).toHaveText("Verbindung: nicht geprüft");
  await page.locator('[data-check-button="openai"]').click();
  await expect(result).toContainText("Verbindung erfolgreich");
  expect(checks).toEqual(["openai"]);
  await result.locator("xpath=ancestor::details[1]").screenshot({ path: testInfo.outputPath("provider-check.png") });
  providers.openai = { status: "unchecked", checked_at: null };
  await page.evaluate(() => loadProviderChecks());
  await expect(result).toHaveText("Verbindung: nicht geprüft");
});
