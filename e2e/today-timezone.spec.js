const { test, expect } = require("@playwright/test");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
// The browser sits in UTC, the athlete in Berlin: from 23:00 UTC their days differ (#5049).
test.use({ serviceWorkers: "block", timezoneId: "UTC" });

const UTC_DAY = "2026-12-14";
const ATHLETE_DAY = "2026-12-15";
const ZONE_KEY = "coach-athlete-timezone";

// Every day-dependent read, in arrival order: its area and its date, null where the server picks the day.
// The bootstrap waits for `release`, so a page can be looked at before the athlete's profile arrived.
// The profile reads are answered from bodies taken before the page starts: a read the handler fetched
// through its route loses the response whenever the page reloads or closes meanwhile, and the page
// starts reads of its own at any time (sync poll, #5077, #5095).
async function startNearBerlinMidnight(page, { storedZone }) {
  const reads = [];
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  const bodies = new Map();
  for (const path of ["/api/bootstrap?local=1", "/api/profile"]) {
    const body = await (await page.request.get(path)).json();
    bodies.set(path, { ...body, profile: { ...body.profile, timezone: "Europe/Berlin" } });
  }
  await page.clock.install({ time: new Date(`${UTC_DAY}T23:30:00Z`) });
  await page.addInitScript(([key, zone]) => {
    if (zone) localStorage.setItem(key, zone); else localStorage.removeItem(key);
  }, [ZONE_KEY, storedZone]);
  await page.route("**/api/state/events*", (route) => route.abort());
  const berlin = async (route) => {
    const url = new URL(route.request().url());
    const body = bodies.get(url.pathname + url.search);
    if (!body) throw new Error(`unexpected profile read ${url.pathname}${url.search}`);
    await route.fulfill({ json: body });
  };
  await page.route("**/api/bootstrap**", async (route) => { await held; await berlin(route); });
  await page.route("**/api/profile", berlin);
  for (const area of ["day", "plan/groups", "race-week", "shopping"]) {
    await page.route(`**/api/nutrition/${area}**`, async (route) => {
      const url = new URL(route.request().url());
      reads.push([area, url.searchParams.get("date")]);
      if (area !== "day") return route.continue();
      return route.fulfill({ json: {
        ok: true, date: url.searchParams.get("date") || ATHLETE_DAY, entry_count: 0, entries: [], drafts: [],
        total_kcal: null, total_carbs_g: null, total_protein_g: null, total_fat_g: null,
      } });
    });
  }
  return { reads, release };
}

async function expectOnlyAthleteDay(page, reads) {
  await expect(page.locator("#nutritionDateName")).toContainText("Heute");
  await expect(page.locator("#nutritionDate")).toHaveValue(ATHLETE_DAY);
  expect(reads.length).toBeGreaterThan(0);
  expect(reads.filter(([, date]) => date !== null && date !== ATHLETE_DAY)).toEqual([]);
  expect(await page.evaluate(() => todayIso())).toBe(ATHLETE_DAY);
}

test("a start with the stored zone knows the athlete's day before the profile arrives @responsive", async ({ page }) => {
  const { reads, release } = await startNearBerlinMidnight(page, { storedZone: "Europe/Berlin" });
  await page.goto("/#nutrition/diary");
  // The bootstrap is held: nothing but the stored zone can tell the day.
  expect(await page.evaluate(() => [state.data, todayIso()])).toEqual([null, ATHLETE_DAY]);
  release();
  await expect(page.locator("#appShell")).toBeVisible();
  await expectOnlyAthleteDay(page, reads);
});

test("a fresh start reads no day before the profile arrives, then only the athlete's day @responsive", async ({ page }) => {
  const { reads, release } = await startNearBerlinMidnight(page, { storedZone: null });
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#authLoading")).toBeVisible();
  expect(reads).toEqual([]);
  release();
  await expect(page.locator("#appShell")).toBeVisible();
  await expectOnlyAthleteDay(page, reads);
  expect(await page.evaluate((key) => localStorage.getItem(key), ZONE_KEY)).toBe("Europe/Berlin");
});

test("a stored snapshot with the profile shows and reads only the athlete's day from the first render @responsive", async ({ page }) => {
  const { reads, release } = await startNearBerlinMidnight(page, { storedZone: "Europe/Berlin" });
  release();
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(JSON.parse(localStorage.getItem("coach-state-snapshot") || "null")?.data?.profile))).toBe(true);
  reads.length = 0;
  await page.reload();
  await expectOnlyAthleteDay(page, reads);
});
