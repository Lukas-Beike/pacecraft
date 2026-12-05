"use strict";

const { expect } = require("@playwright/test");

// The OpenAI card belongs to the in-app Coach and is hidden while it is off, as in production (#4598);
// a Coach spec names it: expandConnections(page, ["openai"]).
const CONNECTIONS = Object.freeze(["garmin", "wahoo", "intervals", "yazio", "calendar", "weather"]);

// Opens the named provider cards in Mehr › Anbindungen (all but the Coach's by default).
async function expandConnections(page, providers = CONNECTIONS) {
  await expect(page.locator('[data-more-segment-panel="connections"]')).toBeVisible();
  for (const provider of providers) {
    const card = page.locator(`#connection-${provider}`);
    if (!(await card.evaluate((element) => element.open))) await card.locator("summary").click();
    await expect(card).toHaveAttribute("open", "");
  }
}

// Opens Mehr › Anbindungen with one provider card expanded and its credential form shown.
async function openCredentials(page, provider) {
  await page.goto("/#more/connections");
  await expect(page.locator("#appShell")).toBeVisible();
  await expandConnections(page, [provider]);
  await expect(page.locator(`#cred-form-${provider}`)).toBeVisible();
}

module.exports = { expandConnections, openCredentials };
