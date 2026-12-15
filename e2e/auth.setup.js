const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require("@playwright/test");

const AUTH_STATE_PATH = process.env.E2E_AUTH_STATE_PATH || path.join(__dirname, "..", "playwright", ".auth", "user.json");

async function authenticate(config) {
  // #3026: an explicit server-free run (E2E_NO_LOGIN=1, never in CI) logs in nowhere; the
  // config then gives every test an empty session. Without the switch nothing changes.
  if (process.env.E2E_NO_LOGIN === "1") {
    if (process.env.CI) throw new Error("E2E_NO_LOGIN is for local server-free specs; CI always logs in.");
    console.warn("E2E_NO_LOGIN=1: no login; only server-free specs (page.setContent) can pass.");
    return;
  }
  const started = performance.now();
  const password = process.env.E2E_APP_PASSWORD;
  if (!password || password.length < 12) {
    throw new Error("E2E_APP_PASSWORD must be set to a fake password of at least 12 characters.");
  }
  const baseURL = config.projects[0]?.use?.baseURL;
  if (!baseURL) throw new Error("The Playwright baseURL is required for E2E authentication.");

  await fs.mkdir(path.dirname(AUTH_STATE_PATH), { recursive: true });
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext({ baseURL });
    const page = await context.newPage();
    await page.goto("/");
    await page.getByLabel("Passwort", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Anmelden" }).click();
    await page.locator("#loginDialog").waitFor({ state: "hidden" });
    await page.locator("#appShell").waitFor({ state: "visible" });
    // Only the session cookies and the athlete's time zone carry over: the start view's device cache
    // (the diary of today, written as the login lands on it) would otherwise reach every test and race
    // its own stubbed reads. The zone is the device of an athlete who logged in before, so "today"
    // is the athlete's day from the first script on (#5049).
    const { cookies } = await context.storageState();
    const timeZone = await page.evaluate(() => localStorage.getItem("coach-athlete-timezone"));
    const origins = timeZone ? [{ origin: new URL(baseURL).origin, localStorage: [{ name: "coach-athlete-timezone", value: timeZone }] }] : [];
    await fs.writeFile(AUTH_STATE_PATH, JSON.stringify({ cookies, origins }));
    await context.close();
  } finally {
    await browser.close();
    if (process.env.E2E_PHASE_TIMINGS_PATH) {
      await fs.writeFile(process.env.E2E_PHASE_TIMINGS_PATH, JSON.stringify({ authentication_seconds: (performance.now() - started) / 1000 }));
    }
  }
}

module.exports = authenticate;
