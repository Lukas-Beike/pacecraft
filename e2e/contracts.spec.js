const { test, expect } = require("./helpers/today");
const { captureReadFixture, installReadFixture } = require("./read-fixture");
const { contrastRatio, showCalendarDay } = require("./helpers/ui");

let fixture;
test.beforeAll(async ({ request }) => { fixture = await captureReadFixture(request); });
test.beforeEach(async ({ page }) => { await installReadFixture(page, fixture); });

async function ready(page) {
  // These UI contracts don't exercise the SSE transport; abort it before the
  // app starts so closed browser contexts don't hold fixture server slots.
  await page.route("**/api/state/events*", (route) => route.abort());
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => state.loadPromise === null)).toBe(true);
  await expect.poll(() => page.evaluate(() => Boolean(state.data))).toBe(true);
  await page.evaluate(() => {
    if (state.stateEventSource) {
      state.stateEventSource.onmessage = null;
      state.stateEventSource.onerror = null;
      state.stateEventSource.close();
      state.stateEventSource = null;
    }
  });
  await page.evaluate(async () => {
    await state.loadPromise?.catch(() => {});
    state.pendingLoads.clear();
  });
  await expect.poll(() => page.evaluate(() => state.loadPromise === null)).toBe(true);
}

test("appearance choice updates the theme and survives reload on this device", { tag: "@responsive" }, async ({ page }) => {
  await ready(page);
  await page.getByRole("link", { name: "Mehr", exact: true }).click();
  await page.locator(".more-area > .more-segment-nav").getByRole("link", { name: "App", exact: true }).click();
  await page.locator("#appearanceSelect").getByRole("radio", { name: "Hell", exact: true }).check();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expect.poll(() => page.locator('meta[name="theme-color"]').getAttribute("content")).toBe("#f4f5f6");
  await page.reload();
  await expect(page.locator("#appearanceSelect").getByRole("radio", { name: "Hell", exact: true })).toBeChecked();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
});

test("light mode keeps performance source badges readable", { tag: "@responsive" }, async ({ page }) => {
  await ready(page);
  await page.evaluate(() => {
    document.documentElement.dataset.theme = "light";
    state.data.performance = { available: true, metrics: {
      weight_kg: { value: 70, unit: "kg", source: "Manuell" },
      cycling_ftp_watts: { value: 250, unit: "W", source: "Garmin Connect" },
    } };
    renderPerformance(state.data.performance);
  });
  await expect(page.locator("#performanceSummary")).toBeHidden();
});

test("profile invalid JSON and incomplete success preserve the dirty draft", async ({ page }) => {
  await ready(page);
  await page.goto("/#more/profile");
  // Every profile section starts closed (#2262).
  await page.locator("#profileForm > details.profile-section").first().locator(":scope > summary").click();
  for (const body of ["{", "<html>proxy error</html>", "{}"] ) {
    await page.route("**/api/profile", (route) => route.request().method() === "PUT"
      ? route.fulfill({ status: 200, contentType: "application/json", body }) : route.continue());
    await page.locator("#profileForm").getByLabel("Name", { exact: true }).fill("Unsaved fixture athlete");
    await page.getByRole("button", { name: "Profil speichern", exact: true }).click();
    await expect(page.locator("#profileDirtyIndicator")).toBeVisible();
    await expect(page.locator("#profileForm").getByLabel("Name", { exact: true })).toHaveValue("Unsaved fixture athlete");
    await expect(page.locator("#toast")).not.toContainText("Athletenprofil gespeichert");
    await page.unroute("**/api/profile");
  }
});

test("fresh service worker keeps the current shell available offline", async ({ page }) => {
  await ready(page);
  await page.evaluate(() => navigator.serviceWorker.ready);
  // The cache name is stamped by the server, so the served worker names it.
  const worker = await (await page.request.get("/service-worker.js")).text();
  const cacheName = worker.match(/const CACHE = "(pacecraft-[0-9a-f]{10})";/)[1];
  expect(await page.evaluate(() => caches.keys())).toEqual([cacheName]);
  // Every stamped asset reference of the shell is in the fresh cache.
  expect(await page.evaluate(async (name) => {
    const cached = new Set((await (await caches.open(name)).keys()).map((request) => new URL(request.url).pathname + new URL(request.url).search));
    const refs = [...document.querySelectorAll("script[src], link[rel~=stylesheet][href], link[rel~=icon][href], link[rel=apple-touch-icon][href]")]
      .map((element) => new URL(element.src || element.href).pathname + new URL(element.src || element.href).search);
    return { refs: refs.length, missing: refs.filter((ref) => !cached.has(ref)) };
  }, cacheName)).toEqual({ refs: expect.any(Number), missing: [] });
  await expect.poll(() => page.evaluate(() => Boolean(localStorage.getItem("coach-state-snapshot")))).toBe(true);
  // Offline means no API at all: the read fixture's routes answer without the network, so the calendar
  // route's start load would succeed, end the snapshot start and store the state again on reload.
  await page.unroute("**/api/**");
  await page.context().setOffline(true);
  try {
    // The device snapshot starts the cached shell without the server.
    await page.reload();
    await expect(page.locator("#appShell")).toBeVisible();
    await expect(page.locator("#loginDialog")).not.toBeVisible();
    // Without stored data the offline start offers the login instead.
    await page.evaluate(() => localStorage.clear());
    await page.reload();
    await expect(page.locator("#loginDialog")).toBeVisible();
    await expect(page.locator("#loginPassword")).toBeEditable();
    expect(await page.evaluate(async () => {
      const names = await caches.keys();
      const cacheName = names.find((name) => /^pacecraft-[0-9a-f]{10}$/.test(name));
      const cache = await caches.open(cacheName);
      return (await cache.keys()).some((request) => new URL(request.url).pathname.startsWith("/api/"));
    })).toBe(false);
  } finally { await page.context().setOffline(false); }
});

test("plan overview deep link focuses and reveals today after loading", { tag: "@responsive" }, async ({ page }) => {
  // Without a connected source the calendar is one empty state (#3936 G-13); the week needs one.
  const projections = ["/api/bootstrap", "/api/performance"].map((path) => fixture.get(path));
  const garmins = projections.map((projection) => projection.garmin);
  projections.forEach((projection) => { projection.garmin = { ...projection.garmin, configured: true }; });
  await page.goto("/#plan/overview");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect.poll(() => page.evaluate(() => state.loadPromise === null && state.loadedAreas.has("plan"))).toBe(true);
  const today = page.locator(".planned-day.is-today");
  await expect(today).toHaveCount(1);
  await expect(today).toBeInViewport();
  const position = await today.evaluate((element) => ({
    top: element.getBoundingClientRect().top,
    viewportHeight: window.innerHeight,
    atBottom: window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 1,
  }));
  expect(position.top).toBeGreaterThanOrEqual(0);
  // One week is shown, so a late weekday sits lower only when the page cannot scroll further.
  expect(position.top < position.viewportHeight / 2 || position.atBottom).toBe(true);
  projections.forEach((projection, index) => { projection.garmin = garmins[index]; });
});

test("current plan payload displays each requested sport exactly", async ({ page }) => {
  await ready(page);
  await page.getByRole("link", { name: "Kalender", exact: true }).click();
  await expect.poll(() => page.evaluate(() => state.loadPromise === null)).toBe(true);
  await page.evaluate(() => {
    const today = timezoneDateKey(state.data?.profile?.timezone, new Date());
    const entries = ["Run", "WeightTraining", "VirtualRide", "Swim"].map((sport, index) => ({
      id: `fixture-sport-${index}`, name: `Fixture ${sport}`, type: sport, sport,
      date: today, duration_minutes: 30, sync_status: "local",
    }));
    state.data.training_calendar = entries;
    renderPlanned(entries);
  });
  for (const [sport, label] of [["Run", "Laufen"], ["WeightTraining", "Kraft"], ["VirtualRide", "Rad indoor"], ["Swim", "Schwimmen"]]) {
    await expect(page.locator(".planned-entry").filter({ hasText: `Fixture ${sport}` }).locator(".planned-meta")).toContainText(label);
  }
});

test("planned agenda prioritizes dates and sessions with compact weather and expandable details", { tag: "@responsive" }, async ({ page }, testInfo) => {
  await ready(page);
  await page.getByRole("link", { name: "Kalender", exact: true }).click();
  await expect.poll(() => page.evaluate(() => state.loadPromise === null)).toBe(true);
  const today = await page.evaluate(() => {
    const date = timezoneDateKey(state.data?.profile?.timezone, new Date());
    state.data.daily_planning_context = [{ date,
      weather: { weather_code: 2, condition: "Leicht bewölkt", temperature_min: 12, temperature_max: 21, precipitation_probability_max: 0, wind_speed_max: 14, wind_gusts_max: 25, wind_direction_dominant: 225, forecast_location: "Emsdetten",
        air_quality: { european_aqi_max: 64, european_aqi_category: "schlecht", uv_index_max: 5.2 },
        pollen: { source: "DWD", region: "Westfälische Tieflandsbucht", levels: { Birke: "1-2" } } },
      appointments: [{ name: "Zeit für Training ab 18 Uhr", all_day: true }],
      checkin: { pain: "Leichte Beschwerden im Knie", day_form: "Gut erholt", soreness: 0, stress: 2, motivation: 8, available_minutes: 60, notes: "<img src=x onerror=alert(1)>" },
      recovery: { sleep_hours: 8, hrv: 54, resting_hr: 48, readiness: 80, body_battery: 85, sources: { sleep_hours: "Garmin Connect", hrv: "Intervals.icu Wellness" } },
    }, { date: addDateKey(date, -1),
      weather: { weather_code: 63, temperature_min: 10, temperature_max: 17, archived_forecast: true, forecast_location: "Emsdetten", precipitation_probability_max: 75, rain_peak_time: "14:00", wind_speed_max: 21.1 },
      recovery: { sleep_hours: 6.5, hrv: 42, resting_hr: 53 },
      checkin: { stress: 5, illness: "Magen-Darm" },
    }];
    state.data.training_calendar = [
      { id: "agenda-run", date, starts_at_local: `${date}T18:30:00`, name: "Lockerer Dauerlauf mit Steigerungen", type: "Run", duration_minutes: 45, description: "Locker laufen. <img src=x onerror=alert(1)>" },
      { id: "agenda-strength", date, name: "Mobilität und Rumpfstabilität", type: "WeightTraining", duration_minutes: 20 },
      { id: "agenda-completed", date: addDateKey(date, 1), started_at_local: `${addDateKey(date, 1)}T07:15:00`, name: "Grundlagenausfahrt", type: "Ride", is_completed_activity: true, moving_duration_s: 3600, distance_m: 28000, training_load: 42, rpe: 3 },
      { id: "agenda-completed-run", date: addDateKey(date, 1), name: "Absolvierte Laufeinheit", type: "Run", is_completed_activity: true, moving_duration_s: 2700, distance_m: 7000 },
      { id: "agenda-completed-swim", date: addDateKey(date, 1), name: "Absolvierte Schwimmeinheit", type: "Swim", is_completed_activity: true, moving_duration_s: 1800, distance_m: 1500 },
      { id: "agenda-completed-strength", date: addDateKey(date, 1), name: "Absolvierte Krafteinheit", type: "WeightTraining", is_completed_activity: true, moving_duration_s: 1800 },
      { id: "agenda-completed-other", date: addDateKey(date, 1), name: "Absolvierte sonstige Einheit", type: "Hike", is_completed_activity: true, moving_duration_s: 1800 },
      // Keeps a plan in the week of date + 1 on Sundays too, so extra activities there still show "Ungeplant".
      { id: "agenda-next-plan", date: addDateKey(date, 1), name: "Geplante Folgeeinheit", type: "Run", duration_minutes: 30 },
      { id: "agenda-matched", date: addDateKey(date, -2), name: "Aktivierung", type: "Ride", duration_minutes: 45, training_load: 25,
        compliance: { status: "completed", percentage: 136, basis: "training_load", actual_activity: { name: "Aktivierung absolviert", type: "Ride", moving_duration_s: 3600, distance_m: 24000, training_load: 34, avg_hr: 125, avg_power: 201 } } },
      { id: "agenda-missed", date: addDateKey(date, -3), name: "Ausgefallene Einheit", type: "Ride", duration_minutes: 45, compliance: { status: "missed", percentage: 0 } },
    ];
    renderPlanned(state.data.training_calendar);
    return date;
  });
  // The week view opens on today's week; on wide screens a unit of it is already open as the detail pane.
  const day = page.locator(`.planned-day[data-date="${today}"]`);
  await expect(day.locator("time")).toHaveAttribute("datetime", today);
  await expect(day.locator(".planned-today-label")).toHaveText("Heute");
  await expect(day.locator(".planned-day-weather")).toContainText("12 / 21 °C");
  await expect(day.locator(".planned-day-health")).toBeVisible();
  await expect(day.locator(".planned-day-calendar")).toBeVisible();
  await expect(day.locator(".planned-entry")).toHaveCount(2);
  // Weather stays a small symbol in the day heading; its details live in the tooltip, not in a block of their own.
  await expect(day.locator(".planned-day-insights, .planned-weather-detail, .planned-weather-metrics, .planned-air-quality")).toHaveCount(0);
  await expect(day.locator(".planned-day-metrics")).toHaveCount(0);
  await expect(day.locator(".planned-day-weather")).toHaveAttribute("title", /Leicht bewölkt\n0 % Regen · 14 km\/h Wind SW · 25 km\/h Böen\nAQI 64 \(schlecht\) · UV 5,2 · Pollen: Birke 1-2/);
  await expect(day).not.toContainText("Emsdetten");
  await expect(day).not.toContainText("Open-Meteo");
  await expect(day.locator(".planned-day-observations img")).toHaveCount(0);
  await expect(page.locator(".planned-week").filter({ has: day }).locator(".planned-week-metrics")).toContainText("Geplant");
  await expect(day.locator(".planned-day-flag")).toHaveText(["AQI 64", "🌿 1-2"]);
  const workout = day.locator(".planned-entry").filter({ hasText: "Lockerer Dauerlauf mit Steigerungen" });
  await expect(workout.locator(".planned-meta")).toHaveText("Laufen · 18:30 · 45 min");
  await expect(workout.locator(".planned-session-header")).toContainText("Laufen · 18:30");
  await expect(workout.locator(".planned-session-header")).toBeVisible();
  if (await workout.evaluate((element) => element.open)) await day.locator(".planned-entry").filter({ hasText: "Mobilität" }).locator("summary").click();
  await expect(workout.locator(".planned-description")).toBeHidden();
  await workout.locator("summary").focus();
  await page.keyboard.press("Enter");
  await expect(workout.locator(".planned-description")).toBeVisible();
  await expect(workout.locator("img")).toHaveCount(0);
  await page.keyboard.press("Enter");
  await expect(workout.locator(".planned-description")).toBeHidden();
  expect(await day.evaluate((element) => {
    const heading = element.querySelector(".planned-day-heading").getBoundingClientRect();
    const firstUnit = element.querySelector(".planned-entry").getBoundingClientRect();
    return heading.bottom <= firstUnit.top + 1 && element.scrollWidth <= element.clientWidth;
  })).toBe(true);
  await day.screenshot({ path: testInfo.outputPath("planned-agenda.png") });
  const previousDate = await page.evaluate((date) => addDateKey(date, -1), today);
  await showCalendarDay(page, previousDate);
  const previous = page.locator(`.planned-day[data-date="${previousDate}"]`);
  await expect(previous).toHaveCount(1);
  await expect(previous.locator(".planned-day-metrics")).toHaveCount(0);
  await expect(previous.locator(".planned-day-health")).toHaveText("Krankheit: Magen-Darm");
  await expect(previous.locator(".planned-day-empty")).toBeVisible();
  await expect(previous.locator(".planned-day-flag")).toHaveText(["💧 75 %"]);
  await expect(previous.locator(".planned-day-weather")).toHaveAttribute("title", /Gespeicherte Wettervorhersage\n75 % Regen \(max\. 14:00 Uhr\) · 21,1 km\/h Wind/);
  await showCalendarDay(page, await page.evaluate((date) => addDateKey(date, -2), today));
  const matched = page.locator(".planned-entry", { hasText: "Aktivierung absolviert" });
  // #2258 mockup A: a done unit is one slim row; status and share of the plan in one, no bars.
  await expect(matched.locator(".planned-entry-status")).toHaveText("✓ Absolviert · 136 %");
  await expect(matched.locator("summary .calendar-workout-profile, .planned-execution, .planned-session-target")).toHaveCount(0);
  await expect(matched.locator(".planned-session-line")).not.toContainText("Laufen");
  await matched.screenshot({ path: testInfo.outputPath("planned-execution.png") });
  await showCalendarDay(page, await page.evaluate((date) => addDateKey(date, -3), today));
  await expect(page.locator(".planned-entry.is-missed .planned-entry-status")).toHaveText("✕ Nicht absolviert");
  await expect(page.locator(".planned-entry.is-missed summary .calendar-workout-profile")).toHaveCount(0);
  await showCalendarDay(page, await page.evaluate((date) => addDateKey(date, 1), today));
  const completed = page.locator(".planned-entry.is-completed").filter({ hasText: "Grundlagenausfahrt" });
  await expect(completed.locator(".planned-session-line")).toContainText("07:15");
  await expect(completed.locator(".planned-entry-status")).toBeVisible();
  if (!(await completed.evaluate((element) => element.open))) await expect(completed.locator(".planned-actual-facts")).toBeHidden();
  const completedHeaders = page.locator(".planned-entry.is-completed .planned-session-header");
  await expect(page.locator(`.planned-day[data-date="${await page.evaluate((date) => addDateKey(date, 1), today)}"] .planned-entry.is-completed`)).toHaveCount(5);
  for (const theme of ["dark", "light"]) {
    await page.evaluate((selectedTheme) => { document.documentElement.dataset.theme = selectedTheme; }, theme);
    // #2985: measure against the background actually painted behind the text. An open
    // card's header is transparent on wide screens (the card carries the tint), so its
    // own backgroundColor reads as black; on Sundays the shown week opens a completed one.
    const computedColors = await completedHeaders.evaluateAll((headers) => headers.map((header) => {
      const layers = [];
      for (let node = header; node; node = node.parentElement) {
        const [red, green, blue, alpha = 1] = getComputedStyle(node).backgroundColor.match(/[\d.]+/g).map(Number);
        if (alpha > 0) layers.push([red, green, blue, alpha]);
        if (alpha >= 1) break;
      }
      const painted = layers.reverse().reduce((under, [red, green, blue, alpha]) => [red, green, blue].map((value, index) => value * alpha + under[index] * (1 - alpha)), [255, 255, 255]);
      return [getComputedStyle(header).color, `rgb(${painted.join(", ")})`];
    }));
    const contrasts = computedColors.map(([foreground, background]) => contrastRatio(foreground, background));
    expect(contrasts.every((ratio) => ratio >= 4.5), `${theme} completed session contrast`).toBe(true);
  }
  if (!(await completed.evaluate((element) => element.open))) await completed.locator(":scope > summary").click();
  // Every value once with German labels.
  const facts = completed.locator(".planned-actual-facts");
  await expect(facts).toContainText("Belastung 42");
  await expect(facts).not.toContainText("Trainingsload");
  await expect(completed.locator(".planned-entry-details")).not.toContainText(/Belastung 42.*Belastung 42/);
  await expect(completed.getByRole("button", { name: "Mit Coach besprechen" })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("JSON errors retain status, reason and retry delay", async ({ page }) => {
  await ready(page);
  await page.route("**/api/fixture-error", (route) => route.fulfill({ status: 429, headers: { "Retry-After": "7" }, json: { error: "Synthetic rate limit", reason: "rate_limited" } }));
  const errors = await page.evaluate(async () => {
    const results = [];
    for (const invoke of [() => AppApi.request("/api/fixture-error", { method: "POST", body: "{}" })]) {
      try { await invoke(); }
      catch (error) { results.push({ status: error.status, reason: error.reason, retryAfter: error.retryAfter, message: error.message }); }
    }
    return results;
  });
  expect(errors).toHaveLength(1);
  for (const error of errors) {
    expect(error).toMatchObject({ status: 429, reason: "rate_limited", retryAfter: 7 });
    expect(error.message).toContain("7 Sekunden");
  }
});

test("analysis charts preserve sources, gaps and dated values", { tag: "@responsive" }, async ({ page }) => {
  const history = (() => {
    const points = Array.from({ length: 90 }, (_, i) => ({
      date: new Date(Date.UTC(2026, 6, 5 + i)).toISOString().slice(0, 10),
      ctl: i === 40 || i === 89 ? null : 40 + i / 10,
      atl: i === 40 || i === 89 ? null : 50 + Math.sin(i / 5) * 10,
      tsb: i === 40 || i === 89 ? null : -10 + Math.cos(i / 5) * 10,
    }));
    const metrics = Object.fromEntries([
      ["cycling_ftp_watts", 250], ["run_threshold_pace_seconds_per_km", 300],
      ["cycling_vo2max_ml_kg_min", 52], ["running_vo2max_ml_kg_min", 54],
    ].map(([key, value]) => [key, ["Intervals.icu", "Garmin Connect"].map((source, index) => ({
      source, source_provider: index ? "garmin" : "intervals", points: points.map((point, i) => ({ date: point.date, value: i >= 36 && i <= 42 ? null : value + index + i / 20 })),
    }))]));
    const preferred_providers = Object.fromEntries(Object.keys(metrics).map((key) => [key, "garmin"]));
    return { start: points[0].date, end: points.at(-1).date, load: { points }, metrics, preferred_providers };
  })();
  const projection = fixture.get("/api/performance");
  await page.route("**/api/performance", (route) => route.fulfill({ json: {
    ...projection, performance: { ...projection.performance, history },
  } }));
  await ready(page);
  await page.getByRole("link", { name: "Analyse", exact: true }).click();
  const charts = page.locator("#analysisHistoryCharts");
  await expect(charts.locator("svg")).toHaveCount(4);
  const running = charts.locator('[data-analysis-section="development-Lauf"]').locator("..");
  const cycling = charts.locator('[data-analysis-section="development-Rad"]').locator("..");
  // Each sport's development sits in its own segment (#2265).
  await expect(running.getByRole("heading", { name: "Entwicklung", exact: true })).toBeVisible();
  await expect(running.getByRole("button", { name: "Entwicklung: Informationen", exact: true })).toBeVisible();
  await expect(cycling).toBeHidden();
  await page.locator('[data-analysis-segment="cycling"]').click();
  await expect(cycling.getByRole("heading", { name: "Entwicklung", exact: true })).toBeVisible();
  await expect(cycling.getByRole("button", { name: "Entwicklung: Informationen", exact: true })).toBeVisible();
  await expect(running).toContainText("Schwellenpace: 5:05 /km");
  await expect(running).toContainText("VO₂max: 59,4 ml/kg/min");
  await expect(cycling).toContainText("FTP: 255,5 W");
  await expect(cycling).not.toContainText("eFTP");
  await expect(cycling).toContainText("VO₂max: 57,4 ml/kg/min");
  await expect(running.locator("path[data-series]")).toHaveCount(2);
  await expect(cycling.locator("path[data-series]")).toHaveCount(2);
  await expect(running).not.toContainText("%");
  await expect(cycling).not.toContainText("%");
  await expect(cycling.locator(".analysis-coverage")).toHaveCount(0);
  await cycling.getByRole("button", { name: "Erklärung zu FTP", exact: true }).click();
  await expect(cycling.locator(".analysis-info-tooltip:not([popover]):not([hidden])")).toContainText(/Daten für \d+ von \d+ Tagen vorhanden\./);
  await page.keyboard.press("Escape");
  expect((await cycling.locator('path[data-series="0"]').first().getAttribute("d")).match(/M/g)).toHaveLength(1);
  const details = cycling.locator("details:not([data-analysis-section])").filter({ has: page.getByText("Werte ansehen", { exact: true }) }).first();
  await details.locator(":scope > summary").click();
  await expect(details).toHaveAttribute("open", "");
  await expect(details.getByRole("table")).toBeVisible();
  await expect(details.getByRole("columnheader", { name: "Wert" })).toBeVisible();
  await expect(details.getByRole("cell", { name: "Garmin Connect" }).first()).toBeVisible();
  const AxeBuilder = require("@axe-core/playwright").default;
  expect((await new AxeBuilder({ page }).include("#analysisHistoryCharts").analyze()).violations).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
  const predictionsText = await charts.locator("#performancePredictions").textContent();
  await page.evaluate(() => renderAnalysisHistory({
    start: "2026-07-05", end: "2026-10-02", load: { points: [] }, metrics: {},
  }));
  await expect(charts.locator("svg")).toHaveCount(0);
  await expect(charts.locator(".empty").filter({ hasText: "Noch keine datierten Werte im Zeitraum vorhanden." })).toHaveCount(0);
  await expect(charts).not.toContainText("Keine Daten");
  await expect(charts.locator("#performancePredictions")).toHaveText(predictionsText);
});
