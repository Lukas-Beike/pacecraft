"use strict";

const { expect } = require("@playwright/test");

// #1784: one status strip instead of stacked banners, ranked by severity.
const THRESHOLDS = { stale_after_days: 56, sdk_failure: null, items: [{ label: "FTP Rad", value_text: "250 W", source_label: "Lokal", age_days: 70, reason: "stale" }] };

// Opens the app on its start view (the Coach with the in-app Coach on, the Kalender with it off). Tests use a
// tall screen unless they check the low-screen layout (under 500 px height).
async function openStart(page, height = 800) {
  await page.setViewportSize({ width: page.viewportSize().width, height });
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => state.initialStateLoaded);
}

// Sets the notices through the data the real render reads, so a later render keeps them.
async function showNotices(page, { coachError = "Das OpenAI-Guthaben ist aufgebraucht.", thresholds = null } = {}) {
  await page.evaluate(({ coachError: error, thresholds: warnings }) => {
    state.data.sync = { ...state.data.sync, last_error: error };
    state.data.threshold_warnings = warnings;
    renderStatus(state.data);
  }, { coachError, thresholds });
}

module.exports = { THRESHOLDS, openStart, showNotices };
