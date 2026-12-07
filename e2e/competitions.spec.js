const { test, expect } = require("@playwright/test");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

async function overview(page) {
  const reads = [], writes = [];
  let fail = false, events;
  await page.route("**/api/bootstrap**", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    return route.fulfill({ json: events ? { ...data, competitions: events } : data });
  });
  page.on("request", (request) => {
    if (request.url().includes("/api/analysis/season") || request.url().includes("/api/analysis/scenarios")) reads.push(request.url());
    if (/POST|PUT|DELETE|PATCH/.test(request.method()) && request.url().includes("/api/")) writes.push(new URL(request.url()).pathname);
  });
  await page.route("**/api/profile", async (route) => {
    if (fail) return route.fulfill({ status: 503, json: { error: "Synthetic read failure" } });
    const response = await route.fetch();
    const data = await response.json();
    return route.fulfill({ json: { ...data, competitions: events } });
  });
  const racePlans = [];
  await page.route("**/api/competitions/*/readiness", (route) => {
    const path = new URL(route.request().url()).pathname;
    racePlans.push(path);
    // A competition without any data: every part unavailable, as the server reports it.
    if (path.includes("/b/")) return route.fulfill({ json: { ok: true, readiness: { status: "ok", season: { phase: "completed", days_to_race: -1 }, race_plan: { status: "unavailable" }, race_weather: { status: "unavailable" }, longest_session: { status: "unavailable" }, taper: { status: "race_passed" }, last_comparable_result: { status: "distance_or_sport_unknown" }, predictions: { garmin: { status: "not_for_sport" }, critical_power_model: { status: "unavailable" } } } } });
    return route.fulfill({ json: { ok: true, readiness: {
      status: "ok",
      season: { phase: "taper", days_to_race: 9, weeks_to_go: 1 },
      longest_session: { status: "observations", longest_duration_s: 5400, duration_share: 1.5, race_duration_s: 3600, sessions: [{ date: "2026-11-26", duration_seconds: 5400 }] },
      taper: { status: "ok", rule_applies: true, final_minutes: 195, reduction_pct: 50, target_reduction_pct: [40, 60], position: "within" },
      last_comparable_result: { status: "ok", competition: { event_date: "2026-05-10" }, result: { sport: "run", duration_s: 6600, distance_m: 21100, avg_speed_mps: 21100 / 6600 } },
      predictions: { garmin: { status: "not_for_sport" }, critical_power_model: { source: "model", fits: [{ sport: "run", status: "ok", cs_mps: 3.9 }] } },
      race_plan: {
        pacing: { status: "ready", method: "equal_effort", profile_rejected: false, sections: [
          { from_km: 0, to_km: 10, grade_pct: 0, pace_s_per_km: 330, time_s: 3300 },
          { from_km: 10, to_km: 12.5, grade_pct: 4, pace_s_per_km: 408, time_s: 1020 },
        ] },
        carbohydrates: { source: "Thomas, Erdman und Burke 2016", weight: { kg: 70, source: "Profil" }, during: { step: "moderate", low_g: 30, high_g: 60 }, before: [
          { kind: "daily", days_before: 1, g_per_kg: [7, 12], grams: [490, 840] },
          { kind: "meal", hours_before: [4, 1], g_per_kg: [1, 4], grams: [70, 280] },
        ] },
        caffeine: { source: "ISSN 2021 · Spriet 2014 · EFSA 2015", efsa_single_dose_mg: 200, confirmed: null, proposal: { status: "ready", weight_kg: 70, doses: [
          { kind: "pre", mg: 210, minutes_from_start: -60, above_efsa_single_dose: true },
        ] } },
      },
      race_weather: { status: "ready", name: "Musterstadt", country: "Deutschland", day: { icon: "⛅", condition: "Teilweise bewölkt", temperature_min: 8, temperature_max: 14, wind_speed_max: 12, precipitation_probability_max: 10 } },
    } } });
  });
  // Use the athlete-local day supplied by the disposable fixture.
  await page.goto("/#plan/overview");
  await expect.poll(() => page.evaluate(() => !state.loadPromise && Boolean(state.data?.profile))).toBe(true);
  const today = await page.evaluate(() => todayIso());
  events = [
    { id: "b", name: "Beta", event_date: today, sport: "run", priority: "B", distance: null },
    { id: "a", name: "Alpha mit einem sehr langen Wettkampfnamen für schmale Bildschirme", event_date: today, sport: "other", sport_detail: "Swimrun", priority: "A", distance: "Sprintdistanz", target: "Ankommen", notes: "<img src=x onerror=alert(1)>", location: "Musterstadt", sync_state: "local_override", starts_at_local: `${today}T08:30:00`, planned_duration_s: 3600 },
    { id: "old", name: "Alt", event_date: "2020-01-02", sport: "ride", priority: "C", distance: 0 },
    { id: "older", name: "Älter", event_date: "2020-01-01", sport: "run", priority: "B", distance: 5000 },
    { id: "undated", name: "Ohne Datum", event_date: "2026-02-30", sport: "run", priority: "B" },
  ];
  await page.evaluate(async () => { await load("/api/bootstrap?local=1", ["profile"]); await AppRouter.navigate("plan/season"); });
  await expect(page.locator("#competitionList > .competition-item > .competition-card")).toHaveCount(3);
  return { reads, writes, racePlans, setEvents(value) { events = value; }, fail(value) { fail = value; } };
}

test("@responsive competition summaries, saved details and archive stay compact and safe", async ({ page }) => {
  const tracked = await overview(page);
  const root = page.locator("#seasonPreparation");
  await expect(page.getByRole("link", { name: "Wettkämpfe", exact: true })).toHaveAttribute("href", "#plan/season");
  await expect(root.getByRole("heading", { name: "Wettkämpfe", exact: true })).toBeVisible();
  await expect(root.locator(".competition-card[open]")).toHaveCount(0);
  const alpha = root.locator('[data-competition-id="a"]');
  const beta = root.locator('[data-competition-id="b"]');
  await expect(root.locator("#competitionList > .competition-item > .competition-card").first()).toHaveAttribute("data-competition-id", "a");
  await expect(alpha.locator("summary")).toContainText("Swimrun · Sprintdistanz · Priorität A · Heute");
  await expect(beta.locator("summary")).toContainText("Distanz unbekannt");
  await alpha.locator("summary").click();
  await expect(alpha).toContainText("08:30");
  await expect(alpha).toContainText("1 h");
  await expect(alpha.locator("xpath=..")).toContainText("Lokal geändert");
  await expect(alpha).toContainText("<img src=x onerror=alert(1)>");
  await expect(alpha.locator("img")).toHaveCount(0);
  const plan = alpha.locator(".race-plan");
  const rows = plan.locator(":scope > .race-plan-rows > div");
  await expect(plan.locator("h4")).toHaveText("Bereitschaft");
  // Run: the Garmin prediction row is left out; the fit is its own row, labelled experimental.
  await expect(rows).toHaveText([/Phase\s*Tapering · noch 1 Woche/, /Längste Einheit\s*1 h 30 min · 150 % der Dauer/, /Taper-Umfang\s*3 h 15 min · −50 %\s*Regel 40–60 %/, /Letztes ähnliches Rennen\s*1:50:00 · 21,1 km · 5:13 \/km/, /CP\/CS\s*4:16 \/km\s*experimentell/]);
  const details = plan.locator("details.race-plan-more");
  await expect(details).not.toHaveAttribute("open", "");
  await details.locator("summary").click();
  await expect(plan).toContainText("gleiche Anstrengung");
  await expect(plan.locator("tbody tr").nth(1)).toHaveText(/km 10–12,5\s*\+4 %\s*6:48 \/km\s*17:00/);
  await expect(plan).toContainText("490–840 g/Tag");
  await expect(plan).toContainText("04:30–07:30");
  await expect(plan).toContainText("30–60 g/h");
  await expect(plan).toContainText("60 min vor dem Start");
  await expect(plan).toContainText("210 mg");
  await expect(plan).toContainText("Einzeldosen bis 200 mg gelten für gesunde Erwachsene als unbedenklich (EFSA 2015)");
  await expect(plan.getByRole("button", { name: "Übernehmen" })).toBeVisible();
  // The caffeine proposal sits in the details too, with its take-over button.
  await expect(plan).toContainText("60 min vor dem Start · 210 mg");
  await expect(plan.getByRole("button", { name: "Übernehmen" })).toBeVisible();
  await expect(plan).toContainText("Open-Meteo · Musterstadt, Deutschland");
  await expect(plan).toContainText("8–14 °C · Wind 12 km/h · Regen 10 %");
  await expect(alpha.locator(".competition-card-facts")).toContainText("Musterstadt");
  expect(tracked.racePlans).toEqual(["/api/competitions/a/readiness"]);
  await expect(beta).not.toHaveAttribute("open", "");
  // A card without any data stays hidden.
  const betaRead = page.waitForResponse("**/api/competitions/b/readiness");
  await beta.locator(":scope > summary").click();
  await betaRead;
  await expect(beta.locator(".race-plan")).toBeHidden();
  await beta.locator(":scope > summary").click();
  const archive = root.locator(".competition-archive");
  await expect(archive).not.toHaveAttribute("open", "");
  await archive.locator(":scope > summary").click();
  await expect(archive.locator(".competition-card").first()).toHaveAttribute("data-competition-id", "old");
  await expect(archive.locator("summary").filter({ hasText: "Alt" }).first()).toContainText("0 km");
  await expect(archive.locator(".race-plan")).toHaveCount(0);
  await expect(root.locator("svg:not(.message-action-icon), form, .season-evidence")).toHaveCount(0);
  await expect(root).not.toContainText(/Wochenumfang|Szenarien vergleichen|Zieldistanzvergleich|Zusätzliche Entlastung/);
  for (const theme of ["dark", "light"]) {
    await page.evaluate((theme) => { document.documentElement.dataset.theme = theme; document.documentElement.style.fontSize = "200%"; }, theme);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  await page.evaluate(() => { document.documentElement.style.fontSize = ""; });
  await alpha.locator(":scope > summary").focus();
  await page.keyboard.press("Enter");
  await expect(alpha).not.toHaveAttribute("open", "");
  expect(tracked.reads).toEqual([]);
  expect(tracked.writes).toEqual([]);
});

test("@responsive failed reads retain event facts and retry shows saved Coach edits", async ({ page }) => {
  const tracked = await overview(page);
  const alpha = page.locator('[data-competition-id="a"]');
  await alpha.locator("summary").click();
  tracked.fail(true);
  await page.evaluate(async () => { await load("/api/bootstrap?local=1", ["profile"]); });
  await expect(page.locator("#competitionReadStatus")).toContainText("Gespeicherter Stand. Aktualisierung fehlgeschlagen.");
  await expect(alpha).toHaveAttribute("open", "");
  // The Coach's successful save reloads canonical profile state through the same load path.
  tracked.setEvents([{ id: "a", name: "Coach-edited target", event_date: await page.evaluate(() => todayIso()), sport: "run", priority: "C", distance: 10000, target: "55 min", sync_state: "local_override" }]);
  tracked.fail(false);
  await page.locator("#competitionRetry").click();
  await expect(alpha).toContainText("Coach-edited target");
  await expect(alpha).toContainText("55 min");
  await expect(alpha).toHaveAttribute("open", "");
  await expect(page.locator("#competitionReadStatus")).toBeEmpty();
  await expect(page.locator("#competitionRetry")).toBeHidden();
  tracked.setEvents([]);
  await page.evaluate(async () => { await load("/api/bootstrap?local=1", ["profile"]); });
  await expect(page.locator("#competitionList")).toHaveText("Noch keine Wettkämpfe gespeichert.");
  expect(tracked.reads).toEqual([]);
  expect(tracked.writes).toEqual([]);
});

test("@responsive past-only lists keep their archive and equal-date name order", async ({ page }) => {
  const tracked = await overview(page);
  tracked.setEvents([
    { id: "z", name: "Zulu", event_date: "2020-01-02", priority: "A", sport: "run" },
    { id: "a", name: "Alpha", event_date: "2020-01-02", priority: "A", sport: "run" },
  ]);
  await page.evaluate(async () => { await load("/api/bootstrap?local=1", ["profile"]); });
  await expect(page.locator("#competitionList > .competition-item > .competition-card")).toHaveCount(0);
  const archive = page.locator(".competition-archive");
  await expect(archive).not.toHaveAttribute("open", "");
  await archive.locator(":scope > summary").click();
  await expect(archive.locator(".competition-card").first()).toHaveAttribute("data-competition-id", "a");
});

test("initial read failures offer retry without claiming an empty competition list", async ({ page }) => {
  await page.route("**/api/bootstrap**", (route) => route.fulfill({ status: 503, json: { error: "Synthetic startup failure" } }));
  await page.route("**/api/profile", (route) => route.fulfill({ status: 503, json: { error: "Synthetic read failure" } }));
  await page.goto("/#plan/season");
  await expect(page.locator("#competitionReadStatus")).toHaveText("Wettkämpfe konnten nicht geladen werden.");
  await expect(page.locator("#competitionRetry")).toBeVisible();
  await expect(page.locator("#competitionList")).toBeEmpty();
});
