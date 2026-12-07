const assert = require("node:assert/strict");
const { test } = require("node:test");
const { loadPublicScript, fakeDocument, textOf } = require("./frontend-harness.cjs");

const context = loadPublicScript("plan-views.js", { AppFormat: require("../public/format.js") });

test("competition distances retain unknown, zero and free-form values", () => {
  for (const value of [null, undefined, "", "  ", -1]) assert.equal(context.competitionDistance(value), "Distanz unbekannt");
  assert.equal(context.competitionDistance(0), "0 km");
  assert.equal(context.competitionDistance(42195), "42,2 km");
  assert.equal(context.competitionDistance("Sprintdistanz"), "Sprintdistanz");
});

test("the competition dialog reads durations and kilometres the way the service stores them", () => {
  for (const [text, seconds] of [["1:30:00", 5400], ["25:30", 1530], ["0:45:10", 2710], ["", null], ["  ", null]]) assert.equal(context.competitionDurationSeconds(text), seconds);
  for (const text of ["90", "1:75", "a:10", "1:2:3:4", "1:-5"]) assert.equal(context.competitionDurationSeconds(text), undefined);
  assert.equal(context.competitionDistanceInput(42195), "42,195");
  assert.equal(context.competitionDistanceInput("10000"), "10");
  assert.equal(context.competitionDistanceInput("Sprintdistanz"), "Sprintdistanz");
  assert.equal(context.competitionDistanceInput(null), "");
  assert.equal(context.competitionDistanceValue("42,2"), "42,2 km");
  assert.equal(context.competitionDistanceValue("10 km"), "10 km");
  assert.equal(context.competitionDistanceValue("Sprintdistanz"), "Sprintdistanz");
  assert.equal(context.competitionSportChoice({ sport: "ride", environment: "virtual" }), "VirtualRide");
  assert.equal(context.competitionSportChoice({ sport: "ride", environment: "outdoor" }), "Ride");
  assert.equal(context.competitionSportChoice({ sport: "other", sport_detail: "Swimrun" }), null);
});

test("invalid event dates stay undated rather than rolling into another month", () => {
  for (const event_date of [null, "", "2026-02-30", "not-a-date"]) assert.equal(context.competitionDate({ event_date }, "2026-10-24"), false);
  assert.equal(context.competitionDate({ event_date: "2026-10-24" }, "2026-10-24"), true);
});

test("race results show time, distance, pace or power and their source", () => {
  assert.equal(context.competitionResult(null), null);
  assert.equal(
    context.competitionResult({ sport: "run", duration_s: 2400, distance_m: 10000, avg_speed_mps: 10000 / 2400, source: "Garmin Connect" }),
    "40:00 · 10,0 km · 4:00 /km (Garmin Connect)",
  );
  assert.equal(
    context.competitionResult({ sport: "ride", duration_s: 3725, distance_m: 40000, avg_power: 251.4, avg_speed_mps: 10.7 }),
    "1:02:05 · 40,0 km · 251 W",
  );
  assert.equal(
    context.competitionResult({ sport: "ride", duration_s: 3600, distance_m: 36000, avg_speed_mps: 10 }),
    "1:00:00 · 36,0 km · 36,0 km/h",
  );
  assert.equal(
    context.competitionResult({ sport: "swim", duration_s: 1500, distance_m: 1500, avg_speed_mps: 1 }),
    "25:00 · 1,5 km · 1:40 /100 m",
  );
  assert.equal(context.competitionResult({ sport: "run", source: "Garmin Connect" }), null);
});

const rendered = loadPublicScript("plan-views.js", { AppFormat: require("../public/format.js"), document: fakeDocument(), URLSearchParams });
const race = { event_date: "2026-11-28", starts_at_local: "2026-11-28T09:00:00" };

test("race plan pacing shows sections with pace or power and its rule", () => {
  const run = rendered.racePlanPacing({ status: "ready", method: "equal_effort", profile_rejected: false, sections: [
    { from_km: 8, to_km: 11, grade_pct: 4, pace_s_per_km: 364, time_s: 1092 },
    { from_km: 15, to_km: 21.1, grade_pct: 0, pace_s_per_km: 294, time_s: 1796 },
  ] }).map(textOf).join("|");
  assert.match(run, /gleiche Anstrengung/);
  assert.match(run, /km 8–11\+4 %6:04 \/km18:12/);
  assert.match(run, /km 15–21,10 %4:54 \/km29:56/);
  const ride = rendered.racePlanPacing({ status: "ready", method: "power_variation", profile_rejected: true, sections: [
    { from_km: 0, to_km: 40, grade_pct: -2, power_pct: -5, power_w: null },
  ] }).map(textOf).join("|");
  assert.match(ride, /± 5 % Leistung · Streckenprofil nicht erkannt/);
  assert.match(ride, /km 0–40−2 %−5 %/);
  assert.match(rendered.racePlanPacing({ status: "unavailable", reason: "duration" }).map(textOf).join(""), /Zielzeit oder erwartete Dauer fehlt/);
  assert.equal(rendered.racePlanPacing({ status: "unavailable", reason: "sport" }).length, 0);
});

test("race plan carbohydrates name the days, the meal window and the rate", () => {
  const text = rendered.racePlanCarbohydrates({
    source: "Thomas, Erdman und Burke 2016",
    weight: { kg: 70, source: "Garmin" },
    during: { step: "high", low_g: 60, high_g: 120, established_max_g: 90 },
    before: [
      { kind: "loading", days_before: 2, g_per_kg: [10, 12], grams: [700, 840] },
      { kind: "meal", hours_before: [4, 1], g_per_kg: [1, 4], grams: null },
    ],
  }, race).map(textOf).join("|");
  assert.match(text, /Thomas, Erdman und Burke 2016 · Gewicht Garmin/);
  assert.match(text, /Do\.? \+ Fr\.?700–840 g\/Tag/);
  assert.match(text, /Sa\.? 05:00–08:001–4 g\/kg/);
  assert.match(text, /Im Rennen60–120 g\/h · Glukose \+ Fruktose · über 90 g\/h unbelegt/);
  assert.match(rendered.racePlanMeal("2026-11-28", "2026-11-28T00:00:00", [4, 1]), /^Sa\.? 4–1 h vor dem Start$/);
  assert.match(rendered.racePlanMeal("2026-11-28", "2026-11-28T02:00:00", [4, 1]), /^Fr\.? 22:00 – Sa\.? 01:00$/);
  assert.equal(rendered.racePlanDuring({ step: "mouth_rinse" }), "kleine Mengen oder Mund spülen");
  assert.equal(rendered.racePlanDays("kein Datum", 1), "1 Tag davor");
});

test("long planned units ask for fuelling and show drinking and carbohydrates with their basis", () => {
  assert.equal(rendered.plannedFuellingQuery({ sport: "ride", environment: "outdoor", planned_duration_s: 9900 }, "2026-11-20"), "sport=ride&environment=outdoor&date=2026-11-20&duration_s=9900");
  // The card's duration in minutes leads, as for the shown duration.
  assert.match(rendered.plannedFuellingQuery({ sport: "run", duration_minutes: 150, planned_duration_s: 1800 }, "2026-11-20"), /duration_s=9000$/);
  for (const entry of [{ sport: "ride", planned_duration_s: 3599 }, { sport: "swim", planned_duration_s: 7200 }, { sport: "run" }]) {
    assert.equal(rendered.plannedFuellingQuery(entry, "2026-11-20"), null);
  }
  const text = rendered.plannedFuellingBlock({
    sweat_rate: { l_per_h: 0.9, sessions: 6, similar: true, temperature_c: [13, 23] },
    drinking: { l_per_h: 0.39, total_l: 1.1, max_l_per_h: 0.9, sodium_g_per_l: [0.5, 0.7] },
    carbohydrate_source: "Thomas, Erdman und Burke 2016",
    carbohydrates: { step: "high", low_g: 60, high_g: 120, established_max_g: 90 },
  }).map(textOf).join("|");
  assert.match(text, /Schweißrate 0,9 l\/h · 6 Einheiten bei 13–23 °C/);
  assert.match(text, /Pro Stunde0,39 l/);
  assert.match(text, /Gesamt1,1 l.*Natrium0,5–0,7 g\/l/);
  assert.match(text, /Thomas, Erdman und Burke 2016.*Pro Stunde60–120 g\/h/);
  const generic = rendered.plannedFuellingBlock({ sweat_rate: null, drinking: { generic_l_per_h: [0.4, 0.8] }, carbohydrates: { step: "moderate", low_g: 30, high_g: 60 } }).map(textOf).join("|");
  assert.match(generic, /Startwert ohne eigene Daten.*Pro Stunde0,4–0,8 l/);
  // A rinse is advice, not a number: no value column for the carbohydrates (#3932 K-12).
  const rinse = rendered.plannedFuellingBlock({ sweat_rate: null, drinking: { generic_l_per_h: [0.4, 0.8] }, carbohydrates: { step: "mouth_rinse" } });
  assert.equal(textOf(rinse.at(-1)), "kleine Mengen oder Mund spülen");
  assert.equal(rinse.at(-1).className, "muted");
  assert.equal(rendered.plannedFuellingRows({ max_l_per_h: 1.2 }).filter(Boolean).map((row) => row.join(":")).join("|"), "Pro Stunde:bis 1,2 l");
  // #3012: a loss within 2 % of the weight needs no drink; the card says so instead of "0 l".
  assert.equal(
    rendered.plannedFuellingRows({ max_l_per_h: 1, l_per_h: 0, total_l: 0, within_loss_share: true, loss_l: 1.33 }).filter(Boolean).map((row) => row.join(":")).join("|"),
    "Pro Stunde:nicht nötig|Verlust:1,33 l · unter 2 % des Gewichts",
  );
  // A small remaining need still shows its amounts; a missing loss leaves only "nicht nötig".
  assert.equal(
    rendered.plannedFuellingRows({ max_l_per_h: 1.08, l_per_h: 0.03, total_l: 0.04 }).filter(Boolean).map((row) => row.join(":")).join("|"),
    "Pro Stunde:0,03 l|Gesamt:0,04 l",
  );
  assert.equal(
    rendered.plannedFuellingRows({ within_loss_share: true }).filter(Boolean).map((row) => row.join(":")).join("|"),
    "Pro Stunde:nicht nötig",
  );
  // An hourly share that rounds to nothing is left out, the total stays.
  assert.equal(
    rendered.plannedFuellingRows({ max_l_per_h: 0.5, l_per_h: 0, total_l: 0.01 }).filter(Boolean).map((row) => row.join(":")).join("|"),
    "Gesamt:0,01 l",
  );
});

test("a planned unit's fuelling is read once per query and only after the view's own reads", async () => {
  // #2991: two renders of the same unit (stored then fresh start, the wide detail pane)
  // asked twice with identical parameters while the view's reads were still running.
  const calls = [];
  const replies = [];
  let settle;
  const settled = new Promise((resolve) => { settle = resolve; });
  const state = { sessionGeneration: 1, initialStateLoaded: false, loadPromise: null };
  const views = loadPublicScript("plan-views.js", {
    AppFormat: require("../public/format.js"),
    document: fakeDocument(),
    URLSearchParams,
    state,
    DATA_LOAD_TIMEOUT_MS: 15_000,
    AppApi: { settled: () => settled },
    api: (path) => { calls.push(path); return replies.shift() || Promise.resolve({ status: "not_long" }); },
  });
  const tick = () => new Promise((resolve) => setImmediate(resolve));
  const query = "sport=ride&environment=outdoor&date=2026-11-20&duration_s=9000";
  const [first, second] = [views.h("section"), views.h("section")];
  views.loadPlannedFuelling(first, query);
  views.loadPlannedFuelling(second, query);
  await tick();
  assert.equal(calls.length, 0, "the read waits while the view still loads");
  settle();
  await tick();
  assert.equal(calls.length, 1, "both renders share one read");
  assert.equal(calls[0], `/api/nutrition/session-fuelling?${query}`);

  // After the start a read goes out at once; a failed one is not kept, so the retry reads again.
  state.initialStateLoaded = true;
  const other = "sport=run&environment=outdoor&date=2026-11-21&duration_s=7200";
  replies.push(Promise.reject(new Error("offline")));
  const failing = views.h("section");
  views.loadPlannedFuelling(failing, other);
  await tick();
  assert.equal(calls.length, 2);
  assert.equal(failing.dataset.state, "failed");
  views.loadPlannedFuelling(failing, other);
  await tick();
  assert.equal(calls.length, 3, "the retry reads again");

  // #4607: a failed intake read keeps the advice of a performed session; the intake is read again next time.
  const advice = "sport=ride&environment=outdoor&date=2026-11-19&duration_s=7200";
  const intakeQuery = "session_id=act_9&date=2026-11-19";
  replies.push(Promise.resolve({ status: "ready", drinking: {}, carbohydrates: {} }), Promise.reject(new Error("offline")));
  const performed = views.h("section");
  views.loadPlannedFuelling(performed, advice, intakeQuery);
  await tick();
  await tick();
  assert.equal(performed.dataset.state, "ready");
  assert.match(textOf(performed), /Verpflegung/);
  assert.match(textOf(performed), /Getrunken–/);
  views.loadPlannedFuelling(views.h("section"), advice, intakeQuery);
  await tick();
  assert.equal(calls.filter((path) => path.includes(intakeQuery)).length, 2, "the failed intake is read again");
  calls.length = 3;

  // A read that waited across a logout is dropped unsent.
  state.loadPromise = Promise.resolve();
  let release;
  const pending = new Promise((resolve) => { release = resolve; });
  views.AppApi = { settled: () => pending };
  const late = views.h("section");
  views.loadPlannedFuelling(late, "sport=ride&environment=indoor&date=2026-11-22&duration_s=3600");
  state.sessionGeneration = 2;
  release();
  await tick();
  assert.equal(calls.length, 3, "a read from an ended session is not sent");
});

test("a performed long session reads its advice and its logged intake", async () => {
  // #4607: the same two reads as the Coach's, the intake of this session beside the advice.
  const ride = { id: "act_7", sport: "ride", environment: "outdoor", started_at_local: "2026-11-20T08:15:00", moving_duration_s: 7500, elapsed_duration_s: 7500 };
  assert.deepEqual({ ...rendered.performedFuellingQueries(ride, "2026-11-21") }, {
    query: "sport=ride&environment=outdoor&date=2026-11-20&duration_s=7500",
    intakeQuery: "session_id=act_7&date=2026-11-20",
  });
  for (const actual of [{ ...ride, moving_duration_s: 3599, elapsed_duration_s: null }, { ...ride, sport: "swim" }, { ...ride, id: "" }]) {
    assert.equal(rendered.performedFuellingQueries(actual, "2026-11-20"), null);
  }
  const plan = {
    status: "ready",
    sweat_rate: { l_per_h: 0.8, sessions: 6, similar: true, temperature_c: [8, 12] },
    drinking: { l_per_h: 0.6, total_l: 1.25, max_l_per_h: 0.8, sodium_g_per_l: [0.5, 0.7] },
    carbohydrates: { step: "high", low_g: 60, high_g: 120 },
  };
  const intake = {
    duration_s: 7500,
    during: { entries: 3, carbs_g: 87.5, carbs_g_per_h: 42, ml_per_h: 500 },
    items: [
      { side: "before", description: "Haferbrei", carbs_g: 60, volume_ml: null },
      { side: "during", description: "Gel", carbs_g: 40, volume_ml: null },
      { side: "during", description: "Sportgetränk", carbs_g: 25, volume_ml: 400 },
      { side: "after", description: "Riegel", carbs_g: null, volume_ml: null },
    ],
  };
  const block = rendered.performedFuellingBlock(plan, intake).map(textOf).join("|");
  assert.match(block, /Schweißrate 0,8 l\/h · 6 Einheiten bei 8–12 °C/);
  assert.match(block, /Empfohlen0,6 l\/h\|?Getrunken0,5 l\/h/);
  assert.match(block, /Einheit von 2 h 5 min/);
  assert.match(block, /Empfohlen60–120 g\/hGegessen42 g\/h/);
  assert.match(block, /Haferbrei · vorher60 g.*Gel40 g.*Sportgetränk · 0,4 l25 g.*Riegel · danach–/);
  // Nothing logged: the values stay unknown, never 0, and no list of entries.
  const none = rendered.performedFuellingBlock(plan, { duration_s: 7500, during: { entries: 0, carbs_g: null, carbs_g_per_h: null, ml_per_h: null }, items: [] }).map(textOf).join("|");
  assert.match(none, /Getrunken–/);
  assert.match(none, /Gegessen–/);
  assert.doesNotMatch(none, /Eingetragen/);

  const calls = [];
  const views = loadPublicScript("plan-views.js", {
    AppFormat: require("../public/format.js"),
    document: fakeDocument(),
    URLSearchParams,
    state: { sessionGeneration: 1, initialStateLoaded: true, loadPromise: null },
    DATA_LOAD_TIMEOUT_MS: 15_000,
    AppApi: { settled: () => Promise.resolve() },
    api: (path) => { calls.push(path); return Promise.resolve(path.includes("session_id=") ? intake : plan); },
  });
  const section = views.h("section");
  views.loadPlannedFuelling(section, "sport=ride&environment=outdoor&date=2026-11-20&duration_s=7500", "session_id=act_7&date=2026-11-20");
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls, [
    "/api/nutrition/session-fuelling?sport=ride&environment=outdoor&date=2026-11-20&duration_s=7500",
    "/api/nutrition/session-fuelling?session_id=act_7&date=2026-11-20",
  ]);
  assert.equal(section.dataset.state, "ready");
  assert.match(section.children.map(textOf).join("|"), /Getrunken0,5 l\/h/);
});

test("race plan caffeine shows the proposal with the EFSA note, then the confirmed line", () => {
  const proposal = { status: "ready", doses: [
    { kind: "pre", mg: 210, minutes_from_start: -60, above_efsa_single_dose: true },
    { kind: "late", mg: 110, minutes_from_start: 140, mg_range: [70, 140] },
  ] };
  const base = { source: "ISSN 2021 · Spriet 2014 · EFSA 2015", efsa_single_dose_mg: 200, proposal };
  const reload = () => {};
  const proposed = rendered.racePlanCaffeine({ ...base, confirmed: null }, { id: "a" }, reload);
  const text = proposed.map(textOf).join("|");
  assert.match(text, /Koffein/);
  assert.match(text, /60 min vor dem Start · 210 mg/);
  // The range stays in one piece: its spaces do not break.
  assert.match(text, /140 min nach dem Start · 110 mg \(70⁠–⁠140 mg\)/);
  assert.match(proposed[1].descendants().find((node) => node.tag === "label").className, /chip/);
  assert.match(text, /Einzeldosen bis 200 mg gelten für gesunde Erwachsene als unbedenklich \(EFSA 2015\)/);
  assert.match(text, /Übernehmen/);
  assert.doesNotMatch(text, /Ändern|Entfernen/);
  // The edit and remove actions are icon buttons with a name, the accepting buttons are push buttons.
  const confirmed = rendered.racePlanCaffeine({ ...base, confirmed: { doses: [proposal.doses[0]] } }, { id: "a" }, reload);
  const confirmedText = confirmed.map(textOf).join("|");
  assert.match(confirmedText, /60 min vor dem Start\|?210 mg/);
  assert.doesNotMatch(confirmedText, /Ändern|Entfernen|Übernehmen|EFSA 2015\)|140 min/);
  const labels = confirmed.flatMap((node) => [node, ...(node.descendants?.() ?? [])]).filter((node) => node.tag === "button").map((node) => [node.className, node.attributes["aria-label"]]);
  assert.deepEqual(plain(labels), [["message-action", "Koffein ändern"], ["message-action", "Koffein entfernen"]]);
  assert.equal(proposed.flatMap((node) => node.descendants?.() ?? []).find((node) => node.tag === "button").className, "push-button");
  assert.match(rendered.racePlanCaffeine({ ...base, proposal: { status: "no_weight" }, confirmed: null }, { id: "a" }, reload).map(textOf).join(""), /Körpergewicht fehlt/);
  assert.equal(rendered.racePlanCaffeine(undefined, { id: "a" }, reload).length, 0);
  assert.equal(rendered.racePlanCaffeineWhen(0), "Zum Start");
  // A weight that dropped since the confirmation is flagged.
  const flagged = rendered.racePlanCaffeine({ ...base, max_mg_per_kg: 6, confirmed: { doses: [proposal.doses[0]] }, confirmed_now: { above_limit: true, mg_per_kg: 6.2 } }, { id: "a" }, reload);
  assert.match(flagged.map(textOf).join("|"), /Beim aktuellen Gewicht 6,2 mg\/kg, über 6 mg\/kg\./);
});

// Values built inside the vm context have another Array prototype; compare them as JSON.
const plain = (value) => JSON.parse(JSON.stringify(value));

function caffeineRun(plan) {
  const sent = [];
  const context = loadPublicScript("plan-views.js", {
    AppFormat: require("../public/format.js"), document: fakeDocument(), URLSearchParams,
    api: async (path, options) => { sent.push([path, JSON.parse(options.body)]); return { change: null }; },
    isSessionEndedError: () => false, $: () => null,
  });
  const nodes = context.racePlanCaffeine(plan, { id: "a" }, () => {});
  const all = nodes.flatMap((node) => [node, ...(node.descendants?.() ?? [])]);
  return { sent, nodes, all, status: all.find((node) => node.tag === "output") };
}

test("the proposed late dose can be left out, one dose stays", async () => {
  const proposal = { status: "ready", doses: [
    { kind: "pre", mg: 210, minutes_from_start: -60 },
    { kind: "late", mg: 110, minutes_from_start: 140, mg_range: [70, 140] },
  ] };
  const base = { source: "s", efsa_single_dose_mg: 200, proposal, confirmed: null };
  const both = caffeineRun(base);
  const checkboxes = both.all.filter((node) => node.type === "checkbox");
  assert.deepEqual(plain(checkboxes.map((node) => node.checked)), [true, true]);
  const apply = both.all.find((node) => node.tag === "button");
  await apply.fire("click");
  assert.deepEqual(plain(both.sent[0][1].doses.map((dose) => dose.kind)), ["pre", "late"]);
  const late = caffeineRun(base);
  late.all.filter((node) => node.type === "checkbox")[1].checked = false;
  await late.all.find((node) => node.tag === "button").fire("click");
  assert.deepEqual(plain(late.sent), [["/api/competitions/caffeine", { id: "a", doses: [{ kind: "pre", mg: 210, minutes_from_start: -60 }] }]]);
  // With every dose unchecked, nothing can be taken over.
  const none = caffeineRun(base);
  const boxes = none.all.filter((node) => node.type === "checkbox");
  for (const box of boxes) { box.checked = false; box.fire("change"); }
  assert.equal(none.all.find((node) => node.tag === "button").disabled, true);
});

test("an emptied field leaves its dose out when a confirmed line is changed, one dose stays", async () => {
  const doses = [{ kind: "pre", mg: 210, minutes_from_start: -60 }, { kind: "late", mg: 110, minutes_from_start: 140 }];
  const run = caffeineRun({ source: "s", efsa_single_dose_mg: 200, proposal: { status: "ready", doses }, confirmed: { doses } });
  const [edit] = run.all.filter((node) => node.tag === "button");
  edit.fire("click");
  const actions = run.nodes.find((node) => node.className === "planned-activity-actions");
  const save = actions.children.find((node) => node.textContent === "Speichern");
  const inputs = run.nodes.find((node) => node.className === "race-plan-rows").descendants().filter((node) => node.tag === "input");
  inputs[1].value = "";
  await save.fire("click");
  assert.deepEqual(plain(run.sent), [["/api/competitions/caffeine", { id: "a", doses: [{ kind: "pre", mg: 210, minutes_from_start: -60 }] }]]);
  inputs[0].value = " ";
  await save.fire("click");
  assert.equal(run.sent.length, 1);
  assert.equal(run.status.textContent, "Mindestens eine Gabe bleibt.");
});

test("race plan weather shows the race-day forecast or names what is missing", () => {
  const ready = rendered.racePlanWeather({
    status: "ready", name: "Musterstadt", country: "Deutschland",
    day: { icon: "🌧️", condition: "Leichter Regen", temperature_min: 6.2, temperature_max: 11, wind_speed_max: 14, precipitation_probability_max: 40 },
  }).map(textOf).join("|");
  assert.match(ready, /Open-Meteo · Musterstadt, Deutschland/);
  assert.match(ready, /🌧️ Leichter Regen · 6–11 °C · Wind 14 km\/h · Regen 40 %/);
  for (const [status, text] of [["pending", "Noch keine Vorhersage"], ["not_found", "Ort nicht gefunden"], ["unavailable", "Vorhersage nicht verfügbar"], ["ready", "Vorhersage nicht verfügbar"]]) {
    assert.match(rendered.racePlanWeather({ status }).map(textOf).join(""), new RegExp(text));
  }
  assert.equal(rendered.racePlanWeather({ status: "no_location" }).length, 0);
  assert.equal(rendered.racePlanWeather({ status: "not_in_horizon" }).length, 0);
  assert.equal(rendered.racePlanWeather(undefined).length, 0);
});

test("race readiness details show the race-day weather without a course profile", () => {
  const details = rendered.raceReadinessDetails({ race_plan: {}, race_weather: { status: "pending" } }, { event_date: "2026-12-20" });
  assert.equal(details.length, 1);
  assert.match(details[0].textContent, /Wetter/);
  assert.equal(rendered.raceReadinessDetails({ race_plan: {} }, { event_date: "2026-12-20" }).length, 0);
  // An unavailable forecast alone does not make a card appear.
  assert.equal(rendered.raceReadinessDetails({ race_plan: {}, race_weather: { status: "unavailable" } }, { event_date: "2026-12-20" }).length, 0);
});

test("race readiness details carry the caffeine line from the readiness payload and keep their open state", () => {
  const caffeine = { source: "s", efsa_single_dose_mg: 200, proposal: { status: "ready", doses: [{ kind: "pre", mg: 210, minutes_from_start: -60 }] }, confirmed: { doses: [{ kind: "pre", mg: 210, minutes_from_start: -60 }] } };
  const details = rendered.raceReadinessDetails({ race_plan: { caffeine } }, { id: "a", event_date: "2026-12-20" }, () => {}, true);
  assert.equal(details.length, 1);
  assert.equal(details[0].open, true);
  assert.match(details[0].textContent, /Koffein.*60 min vor dem Start.*210 mg/);
  assert.equal(rendered.raceReadinessDetails({ race_plan: {} }, { id: "a" }, () => {}, false).length, 0);
});

test("race readiness shows one row per available part, never a blended prediction", () => {
  rendered.dateLabel = (value) => `am ${value}`;
  const readiness = {
    season: { phase: "taper", days_to_race: 9, weeks_to_go: 1 },
    longest_session: { status: "observations", longest_distance_m: 17000, distance_share: 0.81, race_distance_m: 21097, sessions: [{ date: "2026-11-26", distance_meters: 17000 }] },
    taper: { status: "ok", rule_applies: true, final_minutes: 195, reduction_pct: 50, target_reduction_pct: [40, 60], position: "within" },
    last_comparable_result: { status: "ok", competition: { event_date: "2026-05-10" }, result: { sport: "run", duration_s: 6600, distance_m: 21100, avg_speed_mps: 21100 / 6600 } },
    predictions: {
      garmin: { source: "Garmin Connect", metrics: { run_5k_seconds: { value: 1200 }, run_half_marathon_seconds: { value: 6250 } } },
      critical_power_model: { fits: [{ sport: "run", status: "insufficient_data" }, { sport: "run", status: "ok", cs_mps: 3.9 }] },
    },
  };
  assert.deepEqual(Array.from(rendered.raceReadinessRows(readiness), (row) => row.join(" | ")), [
    "Phase | Tapering · noch 1 Woche",
    "Längste Einheit | 17,0 km · 81 % der Distanz | am 2026-11-26",
    "Taper-Umfang | 3 h 15 min · −50 % | Regel 40–60 % | false",
    "Letztes ähnliches Rennen | 1:50:00 · 21,1 km · 5:13 /km | am 2026-05-10",
    "Prognose Garmin | 1:44:10 | Garmin Connect",
    "CP/CS | 4:16 /km | experimentell | true",
  ]);
  // Without a preparation record the stored race distance still picks Garmin's prediction.
  const stored = rendered.raceReadinessRows({ ...readiness, longest_session: { status: "unavailable" }, competition: { distance: "21097" } });
  assert.ok(stored.some((row) => row.join(" | ") === "Prognose Garmin | 1:44:10 | Garmin Connect"));
  const early = rendered.raceReadinessRows({ ...readiness, season: { phase: "build", days_to_race: 60, weeks_to_go: 8 } });
  assert.equal(early.some((row) => row[0] === "Taper-Umfang"), false);
  const outside = rendered.raceReadinessRows({ ...readiness, taper: { ...readiness.taper, position: "below", reduction_pct: 20 } }).find((row) => row[0] === "Taper-Umfang");
  assert.deepEqual([outside[1], outside[3]], ["3 h 15 min · −20 %", true]);
  assert.equal(rendered.raceReadinessRows({
    season: { phase: "completed", days_to_race: -3 },
    longest_session: { status: "unavailable" },
    taper: { status: "race_passed" },
    last_comparable_result: { status: "none" },
    predictions: { garmin: { status: "not_for_sport" }, critical_power_model: { status: "unavailable" } },
  }).length, 0);
});
