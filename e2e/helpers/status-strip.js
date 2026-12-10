"use strict";

const { expect } = require("@playwright/test");

// #1784: one status strip instead of stacked banners, ranked by severity.
// A Garmin Personal API key that expires soon is a warning notice, a rejected one a critical notice.
const KEY_EXPIRING = { garmin: { personal_api: { configured: true, state: "expiring", days_left: 3 } }, provider_freshness: [] };
const KEY_REJECTED = { garmin: { personal_api: { configured: true, state: "rejected" } }, provider_freshness: [] };

// Opens the app on its start view, the Tagebuch. Tests use a
// tall screen unless they check the low-screen layout (under 500 px height).
async function openStart(page, height = 800) {
  await page.setViewportSize({ width: page.viewportSize().width, height });
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => state.initialStateLoaded);
}

// Sets the sync error notice through the data the real render reads, so a later render keeps it.
async function showNotices(page, { syncError = "Die Synchronisierung ist fehlgeschlagen." } = {}) {
  await page.evaluate((error) => {
    state.data.sync = { ...state.data.sync, last_error: error };
    renderStatus(state.data);
  }, syncError);
}

// Sets the key notice of the Garmin card through the real renderer.
async function showKeyNotice(page, data) {
  await page.evaluate((payload) => renderProviderAttention(payload), data);
}

module.exports = { KEY_EXPIRING, KEY_REJECTED, openStart, showKeyNotice, showNotices };
