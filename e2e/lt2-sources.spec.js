const { test, expect } = require("@playwright/test");
const AxeBuilder = require("@axe-core/playwright").default;

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

// #3273, #4518: LT1 and LT2 estimated from the sessions of a window beside Garmin's, adoption per
// value (F8), the second step above 5 % (F9) and the offers of a new LT1 or LT2 (#4135).
const PROVIDER_HR = { key: "garmin|heart_rate|run||2026-11-09", source: "garmin", label: "Garmin", sport: "run", metric: "heart_rate", environment: null, valid_from: "2026-11-09", valid_until: null, threshold: 158, maximum: 186, limits: [130, 145, 155, 158, 186], percent_limits: null, percent_basis: null, threshold_origin: null };
const ZONES = {
  sports: ["ride", "run", "swim"],
  today: "2026-11-16",
  configurations: [PROVIDER_HR],
  effective: [{ sport: "run", metric: "heart_rate", environment: null, key: PROVIDER_HR.key }],
};
// GET /api/thresholds/estimates for the run: the ride has no rows here.
const row = (fields) => ({ status: "ok", reason: null, values: {}, sessions: null, from: null, to: null, quality: null, spread_pct: null, in_effect: false, adopt: [], ...fields });
const lt2Adopt = (source, value, shown, weeks) => ({ sport: "run", source, value, shown, window_weeks: weeks });
function estimatesFor(weeks, { dfa = {} } = {}) {
  return {
    weeks,
    from: "2026-10-10",
    to: "2026-12-05",
    sports: {
      run: {
        lt1: [
          row({ method: "dfa_alpha1", values: { heart_rate_bpm: 142 }, sessions: 7, from: "2026-10-10", to: "2026-12-03", quality: "good", in_effect: true, adopt: [{ percent_lthr: 88, window_weeks: weeks }] }),
          row({ method: "step_test", values: { heart_rate_bpm: 145, pace_seconds_per_km: 312 }, sessions: 1, from: "2026-11-21", to: "2026-11-21", quality: "good", adopt: [{ step_test: "act_1", heart_rate_bpm: 145 }] }),
          row({ method: "steady_sessions", values: { pace_seconds_per_km: 320 }, sessions: 5, from: "2026-10-14", to: "2026-12-02" }),
        ],
        lt2: [
          row({ method: "garmin", values: { heart_rate_bpm: 158, pace_seconds_per_km: 252 }, to: "2026-11-28", in_effect: true, adopt: [lt2Adopt("garmin", "heart_rate", 158, weeks), lt2Adopt("garmin", "pace", 252, weeks)] }),
          row({ method: "dfa_alpha1", values: { heart_rate_bpm: 169, pace_seconds_per_km: 256 }, sessions: 6, from: "2026-10-18", to: "2026-11-30", quality: "good", adopt: [lt2Adopt("dfa_alpha1", "heart_rate", 169, weeks), lt2Adopt("dfa_alpha1", "pace", 256, weeks)], ...dfa }),
          row({ method: "critical_speed", status: "unknown", reason: "Keine unabhängigen 3, 7, 12-Minuten-Belastungen in 42 Tagen.", sessions: 0 }),
        ],
      },
      ride: { lt1: [], lt2: [] },
    },
  };
}
const METRICS = {
  run_threshold_pace_seconds_per_km: { value: 252, unit: "s/km", source: "Garmin", source_provider: "garmin", observed_at: "2026-11-03" },
  run_threshold_hr_bpm: { value: 158, unit: "bpm", source: "Garmin", source_provider: "garmin", observed_at: "2026-11-03" },
};

// #4135: the open offers as the profile read returns them; `routeOffers` serves them on every profile read.
const OFFER_LT2 = { key: "lt2:run:heart_rate:dfa_alpha1:172", threshold: "lt2", sport: "run", metric: "heart_rate", source: "dfa_alpha1", value: 172, unit: "bpm", current: 168, sessions: 4, window_days: 60, quality: "good", spread_pct: 2.1, newest: "2026-11-21", adopt: { sport: "run", source: "dfa_alpha1", value: "heart_rate", shown: 172 } };
const OFFER_LT1 = { ...OFFER_LT2, key: "lt1:run:heart_rate:dfa_alpha1:151", threshold: "lt1", value: 151, current: 148, sessions: 6, spread_pct: 3.4, adopt: { percent_lthr: 88 } };

async function routeOffers(page, offers) {
  const served = { offers };
  await page.route("**/api/profile", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const response = await route.fetch();
    // A reload still in flight when the test ends finds its response disposed; nothing waits for it.
    const json = await response.json().catch(() => null);
    if (json) await route.fulfill({ response, json: { ...json, threshold_offers: served.offers } });
  });
  return served;
}

async function openRunThresholds(page, { estimates = estimatesFor, thresholds = {}, offers = [] } = {}) {
  await page.route("**/api/zones", (route) => (route.request().method() === "GET" ? route.fulfill({ json: ZONES }) : route.fallback()));
  const asked = [];
  await page.route("**/api/thresholds/estimates*", (route) => {
    const weeks = Number(new URL(route.request().url()).searchParams.get("weeks"));
    asked.push(weeks);
    return route.fulfill({ json: estimates(weeks) });
  });
  const served = await routeOffers(page, offers);
  served.asked = asked;
  await page.goto("/#more/profile");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => state.initialStateLoaded);
  await page.evaluate(({ metrics, thresholds: extra }) => {
    const performance = state.data.performance;
    state.data.performance = { ...performance, metrics: { ...performance?.metrics, ...metrics }, thresholds: { ...performance?.thresholds, ...extra } };
  }, { metrics: METRICS, thresholds });
  await page.locator("#zoneSettings > summary").click();
  await page.locator('#zoneSportTabs [data-zone-sport="run"]').click();
  return served;
}

test("@responsive Schwellen lists LT1 and LT2 per method with value, basis or reason (#4518)", async ({ page }) => {
  await openRunThresholds(page);
  const area = page.locator('[data-zone-box="thresholds"] [data-threshold-estimates="run"]');
  await expect(area.locator("h4")).toHaveText("Aus Einheiten schätzen");
  await expect(area.locator("[data-threshold-weeks]")).toHaveText(["6 Wochen", "8 Wochen", "12 Wochen"]);
  await expect(area.locator('[data-threshold-weeks="8"]')).toHaveAttribute("aria-pressed", "true");
  await expect(area.locator("h5")).toHaveText(["Aerob (LT1)", "Anaerob (LT2)"]);
  const lt1 = area.locator('[data-threshold-list="lt1"] .lt2-source');
  await expect(lt1).toHaveCount(3);
  await expect(lt1.nth(0)).toContainText("DFA-α1 0,75");
  await expect(lt1.nth(0)).toContainText("142 bpm");
  await expect(lt1.nth(0)).toContainText("7 Läufe · 10.10.–03.12.");
  await expect(lt1.nth(0)).toContainText("gilt");
  await expect(lt1.nth(0).getByRole("button", { name: "Übernehmen" })).toHaveCount(0);
  await expect(lt1.nth(1)).toContainText("145 bpm · 5:12 /km");
  await expect(lt1.nth(1)).toContainText("1 Test · 21.11.");
  await expect(lt1.nth(1).getByRole("button", { name: "Übernehmen" })).toHaveCount(1);
  await expect(lt1.nth(2)).toContainText("5:20 /km");
  await expect(lt1.nth(2).getByRole("button", { name: "Übernehmen" })).toHaveCount(0);
  const lt2 = area.locator('[data-threshold-list="lt2"] .lt2-source');
  await expect(lt2).toHaveCount(3);
  await expect(lt2.nth(0)).toContainText("Garmin");
  await expect(lt2.nth(0)).toContainText("158 bpm · 4:12 /km");
  await expect(lt2.nth(0)).toContainText("vom 28.11.");
  await expect(lt2.nth(0)).toContainText("gilt");
  // #3297: the quality without the word "Schätzung"; the method name stays.
  await expect(lt2.nth(1)).toContainText("Qualität gut");
  await expect(area).not.toContainText("Schätzung");
  await expect(lt2.nth(1)).toContainText("169 bpm · 4:16 /km");
  await expect(lt2.nth(1)).toContainText("6 harte Läufe · 18.10.–30.11.");
  await expect(lt2.nth(2)).toContainText("unbekannt");
  await expect(lt2.nth(2).getByRole("button", { name: "Übernehmen" })).toHaveCount(0);
  const results = await new AxeBuilder({ page }).include('[data-zone-box="thresholds"]').analyze();
  expect(results.violations).toEqual([]);
});

test("the window switch reads the estimates again and the adoption names that window (#4518)", async ({ page }) => {
  const served = await openRunThresholds(page);
  const area = page.locator('[data-zone-box="thresholds"] [data-threshold-estimates="run"]');
  await expect(area.locator('[data-threshold-list="lt2"] .lt2-source')).toHaveCount(3);
  await area.locator('[data-threshold-weeks="12"]').click();
  await expect(area.locator('[data-threshold-weeks="12"]')).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => served.asked.at(-1)).toBe(12);
  await expect(area.locator('[data-threshold-list="lt2"] .lt2-source')).toHaveCount(3);
  const requests = [];
  await page.route("**/api/zones/lt2/adopt", async (route) => {
    requests.push(route.request().postDataJSON());
    await route.fulfill({ json: { threshold_receipt: { changes: [], text: "", hints: [], previews: [] } } });
  });
  await area.locator('[data-threshold-list="lt2"] [data-lt2-source="dfa_alpha1"]').getByRole("button", { name: "Übernehmen" }).click();
  const dialog = page.locator("#lt2AdoptDialog");
  await dialog.getByRole("checkbox", { name: "Pace 4:16 /km" }).uncheck();
  await dialog.getByRole("button", { name: "Übernehmen" }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toEqual({ sport: "run", source: "dfa_alpha1", value: "heart_rate", shown: 169, window_weeks: 12 });
});

test("@responsive the notes sit under the value they concern (#3920)", async ({ page }) => {
  const estimates = (weeks) => estimatesFor(weeks, { dfa: { range: { heart_rate_bpm: [-24, 16], basis: "Limits of Agreement gegen VT2, Rogers et al. 2021 (R76)" } } });
  const thresholds = {
    unsupported_by_recent_effort: { run: { threshold_pace_seconds_per_km: 252, best_pace_seconds_per_km: 278, distance_meters: 5000, window_days: 90, date: "2026-11-01" } },
    recorded_max_hr_above: { value: 191, date: "2026-09-14", stored_max_hr: 186, window_days: 365 },
  };
  await openRunThresholds(page, { estimates, thresholds });
  const box = page.locator('[data-zone-box="thresholds"]');
  await expect(box.locator('[data-threshold-note="effort"]')).toHaveText("5-km-Bestwert 4:38 /km (90 T.) · Test empfohlen");
  const lt2 = box.locator('[data-threshold-list="lt2"]');
  await expect(lt2.locator('[data-lt2-source="dfa_alpha1"] .lt2-source-values')).toHaveText("169 bpm (−24/+16) · 4:16 /km");
  await expect(lt2.locator('[data-lt2-source="critical_speed"] .lt2-source-values')).toHaveText("unbekannt");
  await expect(page.locator('[data-zone-box="heart_rate"] [data-zone-note="max-hr"]')).toContainText("Brustgurt 191 bpm am ");
  const results = await new AxeBuilder({ page }).include("#zoneOverview").analyze();
  expect(results.violations).toEqual([]);
});

test("adopting DFA-α1 offers each value and asks once more above 5 %", async ({ page }) => {
  await openRunThresholds(page);
  const requests = [];
  await page.route("**/api/zones/lt2/adopt", async (route) => {
    const body = route.request().postDataJSON();
    requests.push(body);
    if (!body.confirm_deviation) {
      await route.fulfill({ status: 409, json: { error: "Herzfrequenz 169 bpm weicht 7 % vom geltenden Wert ab.", reason: "lt2_deviation" } });
      return;
    }
    await route.fulfill({ json: { threshold_receipt: { changes: [{ id: "change-1", entity_type: "zone_configuration", action: "create", after_hash: "x" }], text: "LT2 169 bpm · HF-Zonen angepasst", hints: [], previews: [] } } });
  });
  await page.locator('[data-threshold-list="lt2"] [data-lt2-source="dfa_alpha1"]').getByRole("button", { name: "Übernehmen" }).click();
  const dialog = page.locator("#lt2AdoptDialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.locator(".chip")).toHaveText(["Herzfrequenz 169 bpm", "Pace 4:16 /km"]);
  // F8: only the pulse is adopted.
  // The chip's checkbox lies over its label, so the checkbox itself is unchecked.
  await dialog.getByRole("checkbox", { name: "Pace 4:16 /km" }).uncheck();
  await dialog.getByRole("button", { name: "Übernehmen" }).click();
  const confirmation = page.locator("#confirmationDialog");
  await expect(confirmation.locator("#confirmationDialogTitle")).toHaveText("Große Abweichung");
  await expect(confirmation.locator("#confirmationDialogMessage")).toContainText("weicht 7 %");
  await confirmation.getByRole("button", { name: "Trotzdem übernehmen" }).click();
  await expect(page.locator("#zoneReceipt")).toContainText("DFA-α1: LT2 169 bpm · HF-Zonen angepasst");
  expect(requests.map((body) => [body.value, body.shown, Boolean(body.confirm_deviation)])).toEqual([["heart_rate", 169, false], ["heart_rate", 169, true]]);
});

test("@responsive the offers are cards above the thresholds, from 1100 px rows of one card (#4135)", async ({ page }) => {
  await openRunThresholds(page, { offers: [OFFER_LT1, OFFER_LT2] });
  const box = page.locator("#zoneOverview [data-threshold-offers]");
  await expect(box).toBeVisible();
  expect(await box.evaluate((element) => element.nextElementSibling.dataset.zoneBox)).toBe("thresholds");
  await expect(box.locator('[data-threshold-offer="lt2:run:heart_rate:dfa_alpha1:172"]')).toContainText("172 bpm");
  if (page.viewportSize().width >= 1100) {
    await expect(box.locator(".threshold-offer")).toHaveCount(1);
    await expect(box.locator("h3")).toHaveText("Neue Schwellen nach dem Lauf am 21.11.");
    await expect(box.locator(".threshold-offer-row")).toHaveText([/LT1151 bpmbisher 148 · DFA-α1 0,75 · 6 Läufe in 60 Tagen · gut/, /LT2172 bpmbisher 168 · DFA-α1 0,5 · 4 harte Läufe in 60 Tagen · gut/]);
  } else {
    await expect(box.locator(".threshold-offer")).toHaveCount(2);
    const card = box.getByRole("region", { name: "Neue Schwelle LT2" });
    await expect(card.locator("h3")).toHaveText("Neue LT2");
    await expect(card).toContainText("nach dem Lauf am 21.11.");
    await expect(card.locator(".threshold-offer-value")).toHaveText(/172 bpm\s*bisher 168/);
    await expect(card.locator("dd")).toHaveText(["DFA-α1 0,5 · Brustgurt", "4 harte Läufe in 60 Tagen", "gut · Spanne 2,1 %"]);
  }
  for (const button of await box.getByRole("button").all()) expect((await button.boundingBox()).height).toBeGreaterThanOrEqual(44);
  expect((await new AxeBuilder({ page }).include("[data-threshold-offers]").analyze()).violations).toEqual([]);
});

test("Übernehmen posts the offer's adopt body, Verwerfen removes its card (#4135)", async ({ page }) => {
  const served = await openRunThresholds(page, { offers: [OFFER_LT1, OFFER_LT2] });
  const adopted = [];
  await page.route("**/api/zones/lt2/adopt", async (route) => {
    adopted.push(route.request().postDataJSON());
    await route.fulfill({ json: { threshold_receipt: { changes: [{ id: "change-1", entity_type: "zone_configuration", action: "create", after_hash: "x" }], text: "LT2 172 bpm", hints: [], previews: [] } } });
  });
  const dismissed = [];
  await page.route("**/api/zones/threshold-offers/dismiss", async (route) => {
    dismissed.push(route.request().postDataJSON());
    served.offers = [OFFER_LT1];
    await route.fulfill({ json: { threshold_offers: served.offers } });
  });
  const offer = page.locator('#zoneOverview [data-threshold-offer="lt2:run:heart_rate:dfa_alpha1:172"]');
  await offer.getByRole("button", { name: "Übernehmen" }).click();
  await expect(page.locator("#zoneReceipt")).toContainText("DFA-α1 0,5: LT2 172 bpm");
  expect(adopted).toEqual([{ sport: "run", source: "dfa_alpha1", value: "heart_rate", shown: 172 }]);
  await page.locator('#zoneOverview [data-threshold-offer="lt2:run:heart_rate:dfa_alpha1:172"]').getByRole("button", { name: "Verwerfen" }).click();
  await expect(page.locator('#zoneOverview [data-threshold-offer="lt2:run:heart_rate:dfa_alpha1:172"]')).toHaveCount(0);
  await expect(page.locator('#zoneOverview [data-threshold-offer="lt1:run:heart_rate:dfa_alpha1:151"]')).toBeVisible();
  expect(dismissed).toEqual([{ key: "lt2:run:heart_rate:dfa_alpha1:172" }]);
});

// #4315: the adopt's reload reads the profile before Verwerfen and answers after it; the
// dismissed card stays gone.
test("a profile read taken before Verwerfen does not bring the dismissed offer back (#4315)", async ({ page }) => {
  const served = await openRunThresholds(page, { offers: [OFFER_LT1, OFFER_LT2] });
  let holding = false;
  await page.route("**/api/zones/lt2/adopt", (route) => {
    // The adopt's own reload is the next profile read.
    holding = true;
    return route.fulfill({ json: { threshold_receipt: { changes: [{ id: "change-1", entity_type: "zone_configuration", action: "create", after_hash: "x" }], text: "LT2 172 bpm", hints: [], previews: [] } } });
  });
  await page.route("**/api/zones/threshold-offers/dismiss", (route) => {
    served.offers = [OFFER_LT1];
    return route.fulfill({ json: { threshold_offers: served.offers } });
  });
  // That read is held until after Verwerfen; it still names LT2.
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  let caught;
  const caughtRead = new Promise((resolve) => { caught = resolve; });
  let landed;
  const heldLanded = new Promise((resolve) => { landed = resolve; });
  await page.route("**/api/profile", async (route) => {
    if (route.request().method() !== "GET" || !holding) return route.fallback();
    holding = false;
    const offers = served.offers;
    caught();
    const response = await route.fetch();
    const json = await response.json().catch(() => null);
    await held;
    if (json) await route.fulfill({ response, json: { ...json, threshold_offers: offers } });
    landed();
  });
  const offer = page.locator('#zoneOverview [data-threshold-offer="lt2:run:heart_rate:dfa_alpha1:172"]');
  await offer.getByRole("button", { name: "Übernehmen" }).click();
  await caughtRead;
  await offer.getByRole("button", { name: "Verwerfen" }).click();
  await expect(offer).toHaveCount(0);
  release();
  await heldLanded;
  // The old read and the zones read after it render nothing back, and the read after the
  // dismissal leaves the stored state without it.
  await expect(page.locator("#zoneOverview [data-threshold-offer]")).toHaveCount(1);
  await page.waitForTimeout(1000);
  await expect(page.locator('#zoneOverview [data-threshold-offer="lt1:run:heart_rate:dfa_alpha1:151"]')).toBeVisible();
  await expect(offer).toHaveCount(0);
  await page.waitForFunction(() => !state.data.threshold_offers.some((item) => item.key.startsWith("lt2:")));
  await expect(offer).toHaveCount(0);
});

test("@responsive Analyse shows Neue Schwelle above Aktuelle Werte for its sport only, and Verwerfen hides it (#4135)", async ({ page }) => {
  const served = await routeOffers(page, [OFFER_LT2, OFFER_LT1]);
  const dismissed = [];
  await page.route("**/api/zones/threshold-offers/dismiss", async (route) => {
    const { key } = route.request().postDataJSON();
    dismissed.push(key);
    served.offers = served.offers.filter((offer) => offer.key !== key);
    await route.fulfill({ json: { threshold_offers: served.offers } });
  });
  // Laufen needs values of its own, or its empty state stands in for the whole tab.
  await page.route("**/api/performance", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    data.performance.metrics = { ...data.performance.metrics, ...METRICS };
    await route.fulfill({ response, json: data });
  });
  await page.goto("/#analysis/running");
  await expect(page.locator("#appShell")).toBeVisible();
  const card = page.getByRole("region", { name: "Neue Schwelle", exact: true });
  await expect(card).toBeVisible();
  // A later area (the chat, read after the bootstrap when the Coach is on, #4434) may render the view once more.
  await expect.poll(() => card.evaluate((element) => element.parentElement?.nextElementSibling?.id)).toBe("currentPerformance");
  await expect(card.locator(".threshold-offer-line")).toHaveText([/LT2 · 172 bpm\s*bisher 168 · DFA-α1 · 4 Läufe/, /LT1 · 151 bpm\s*bisher 148 · DFA-α1 · 6 Läufe/]);
  await expect(card.getByRole("button", { name: "Übernehmen" })).toHaveCount(2);
  await expect(card.getByRole("link", { name: "Details in Zonen & Schwellen" })).toBeVisible();
  expect((await new AxeBuilder({ page }).include("#analysisThresholdOffers").analyze()).violations).toEqual([]);
  await page.evaluate(async () => { await AppRouter.navigate("analysis/cycling", { historyMode: "replace" }); });
  await expect(card).toBeHidden();
  await page.evaluate(async () => { await AppRouter.navigate("analysis/running", { historyMode: "replace" }); });
  await card.getByRole("button", { name: "Verwerfen" }).click();
  await expect(page.locator("#analysisThresholdOffers .threshold-offer")).toHaveCount(0);
  expect(dismissed).toEqual([OFFER_LT2.key, OFFER_LT1.key]);
});

test("@responsive the new-threshold notification link opens Zonen & Schwellen on its sport (#4135)", async ({ page }) => {
  await page.route("**/api/zones", (route) => (route.request().method() === "GET" ? route.fulfill({ json: ZONES }) : route.fallback()));
  await routeOffers(page, []);
  await page.goto("/#more/profile/run");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("#zoneSettings")).toHaveJSProperty("open", true);
  await expect(page.locator('#zoneSportTabs [data-zone-sport="run"]')).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => page.evaluate(() => location.hash)).toBe("#more/profile");
});

test("@responsive without offers there is no offer card (#4135)", async ({ page }) => {
  await openRunThresholds(page);
  await expect(page.locator('[data-zone-box="thresholds"]')).toBeVisible();
  await expect(page.locator("#zoneOverview [data-threshold-offers]")).toBeHidden();
  await expect(page.locator(".threshold-offer")).toHaveCount(0);
});

test("@responsive a zone box without a max-HR note shows no stray text (#4230)", async ({ page }) => {
  await openRunThresholds(page);
  const boxes = page.locator("#zoneOverview [data-zone-box]");
  await expect(boxes.first()).toBeVisible();
  // DOM append wrote a missing note as the text "null" below the zones.
  const stray = await boxes.evaluateAll((nodes) => nodes.flatMap((node) => [...node.childNodes])
    .filter((child) => child.nodeType === Node.TEXT_NODE && child.textContent.trim()).map((child) => child.textContent));
  expect(stray).toEqual([]);
});
