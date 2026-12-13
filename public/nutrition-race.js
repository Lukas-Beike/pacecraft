// The race week card on top of the Verpflegung tab (#4913, #4984): the two loading days, the race-morning meal and the fuelling plan, with the
// plan's editor. The server reads and stores; plan text is the athlete's or an MCP client's, shown as text only.
const NUTRITION_RACE_PATH = "/api/nutrition/race-week";
const NUTRITION_RACE_PLAN_PATH = "/api/nutrition/race-plan";
const NUTRITION_RACE_FOODS_SHOWN = 5;
const NUTRITION_RACE_BASE_KEYS = ["volume_ml", "sodium_mg"];
let nutritionRaceRead = null;
// The stored step a form row was made from: its milliliters and sodium are kept on a save, which has no field for them.
const nutritionRaceBases = new WeakMap();

// "Fr 24.04", or "Fr 24.04." with a trailing dot.
function nutritionRaceDay(date, trailingDot = false) {
  const weekday = new Intl.DateTimeFormat("de-DE", { weekday: "short", timeZone: "UTC" }).format(new Date(`${date}T12:00:00Z`)).replace(".", "");
  return `${weekday} ${date.slice(8, 10)}.${date.slice(5, 7)}${trailingDot ? "." : ""}`;
}

function nutritionRaceGrams(value) {
  return value == null ? "–" : `${AppFormat.number(value, { digits: 1 })} g`;
}

function nutritionRaceLoadingRow(day, weight) {
  const [low, high] = day.target_g || [];
  const perKg = day.g_per_kg.join("–");
  const kg = weight == null ? "" : ` bei ${AppFormat.number(weight, { digits: 1 })} kg`;
  const goal = day.target_g ? `Ziel ${low}–${high} g (${perKg} g/kg${kg})` : `Ziel ${perKg} g/kg`;
  // A sum of the known values names the entries without one: it is not the day's total.
  const partial = (value, missing) => {
    const note = value != null && missing ? ` (${missing} ohne Angabe)` : "";
    return nutritionRaceGrams(value) + note;
  };
  const noCarbs = day.entries_without_carbs ? ` · ${day.entries_without_carbs} ohne KH-Angabe` : "";
  const eaten = day.entries ? `Ballaststoffe ${partial(day.fiber_g, day.entries_without_fiber)} · Fett ${partial(day.fat_g, day.entries_without_fat)}${noCarbs}` : "noch nichts eingetragen";
  const scale = Math.max((high ?? 0) * 1.25, day.carbs_g ?? 0, 1);
  return h("div", "nutrition-fuelling-row",
    h("div", "nutrition-fuelling-top", h("strong", null, `${nutritionRaceDay(day.date)} · Laden`), h("strong", null, nutritionRaceGrams(day.carbs_g))),
    nutritionFuellingTrack(day.carbs_g, day.target_g ? { low_g: low, high_g: high } : null, scale),
    h("span", "nutrition-fuelling-detail", `${goal} · ${eaten}`));
}

// "05:30–08:30": the window 4 to 1 hours before the start; "" without a known start.
function nutritionRaceMealWindow(start) {
  if (!start) return "";
  const minutes = Number(start.slice(0, 2)) * 60 + Number(start.slice(3, 5));
  const clock = (offset) => { const value = (minutes + offset + 1440) % 1440; return `${String(Math.floor(value / 60)).padStart(2, "0")}:${String(value % 60).padStart(2, "0")}`; };
  return `${clock(-240)}–${clock(-60)}`;
}

function nutritionRaceMealRow(read) {
  const meal = read.pre_race_meal;
  const [low, high] = meal.target_g || [];
  const perKg = `${meal.g_per_kg.join("–")} g/kg, ${meal.hours_before.slice().reverse().join("–")} h vor dem Start`;
  return h("div", "nutrition-fuelling-row",
    h("div", "nutrition-fuelling-top", h("strong", null, [`${nutritionRaceDay(read.race.date)} · Frühstück`, nutritionRaceMealWindow(read.plan?.start_time)].filter(Boolean).join(" ")), h("strong", null, nutritionRaceGrams(meal.carbs_g))),
    h("span", "nutrition-fuelling-detail", meal.target_g ? `Ziel ${low}–${high} g (${perKg})` : `Ziel ${perKg}`));
}

function nutritionRaceFoods(foods) {
  if (!foods?.length) return null;
  return h("div", "nutrition-fuelling-row",
    h("strong", null, "Gut zum Laden"),
    foods.slice(0, NUTRITION_RACE_FOODS_SHOWN).map((food) => h("span", "nutrition-fuelling-detail", `${food.name} · ${nutritionRaceGrams(food.carbs_g)} KH / ${nutritionRaceGrams(food.fiber_g)} Ballaststoffe`)));
}

// "Ziel ab 2,5 h: 60–120 g/h · noch nicht gesichert · Erprobt: Lauf 06.04 mit 66 g/h"
function nutritionRaceNote(read) {
  const { advised, rehearsal, plan_g_per_h: rate } = read;
  const range = advised?.low_g != null ? `${advised.low_g}–${advised.high_g} g/h` : "";
  const target = { high: `Ziel ab 2,5 h: ${range}`, moderate: `Ziel bis 2,5 h: ${range}` }[advised?.step];
  const unsure = rate != null && advised?.established_max_g != null && rate > advised.established_max_g;
  const best = rehearsal?.best_g_per_h == null ? null : `${AppFormat.number(rehearsal.best_g_per_h, { digits: 0 })} g/h`;
  // A run counts when it reached 90 % of the plan's rate and the athlete marked it "gut vertragen" (#4925).
  const stomach = NUTRITION_TOLERANCE_MARKS[rehearsal?.best_tolerance] || "Magen noch nicht eingetragen";
  let tried = null;
  if (rehearsal?.status === "rehearsed") tried = `Erprobt: Lauf ${rehearsal.best_date.slice(8, 10)}.${rehearsal.best_date.slice(5, 7)} mit ${best} · ${stomach}`;
  else if (rehearsal?.status === "not_rehearsed") tried = best ? `Noch nicht erprobt · bisher höchstens ${best} · ${stomach}` : "Noch nicht erprobt";
  return [target, unsure ? "noch nicht gesichert" : null, tried].filter(Boolean).join(" · ");
}

// "Koffein: mindestens 210 mg (3,0 mg/kg, 1 Schritt unbekannt) · −60 min 100 mg" and the reference line under it; nothing
// without a step of known caffeine. An unknown step is never counted as 0 (#4930).
function nutritionRaceCaffeine(caffeine) {
  if (caffeine?.total_mg == null) return [];
  const mg = (value) => `${AppFormat.number(value, { digits: 0 })} mg`;
  const ref = caffeine.reference;
  const unknown = caffeine.unknown_steps;
  const notes = [];
  if (caffeine.mg_per_kg != null) notes.push(`${AppFormat.number(caffeine.mg_per_kg, { digits: 1, minDigits: 1 })} mg/kg`);
  if (unknown) notes.push(`${unknown} ${unknown === 1 ? "Schritt" : "Schritte"} unbekannt`);
  const total = `Koffein: ${unknown ? "mindestens " : ""}${mg(caffeine.total_mg)}`;
  const steps = caffeine.steps.filter((step) => step.mg).map((step) => `${String(step.minute).replace("-", "−")} min ${mg(step.mg)}`);
  const line = [notes.length ? `${total} (${notes.join(", ")})` : total, ...steps, caffeine.above_max ? `über ${ref.max_mg_per_kg} mg/kg` : null].filter(Boolean).join(" · ");
  const late = ref.late_mg_per_kg ? `, ab 2 h spät ${ref.late_mg_per_kg.join("–")} mg/kg` : "";
  const advice = `Richtwert: ${ref.pre_mg_per_kg} mg/kg etwa ${ref.pre_minutes_before} min vor dem Start${late}; EFSA: höchstens ${ref.efsa_single_mg} mg auf einmal, ${ref.efsa_day_mg} mg am Tag`;
  return [h("p", { className: "nutrition-fuelling-detail", dataset: { raceCaffeine: "" } }, line), h("p", { className: "nutrition-fuelling-detail", dataset: { raceCaffeineReference: "" } }, advice)];
}

function nutritionRacePlanSection(read) {
  const { plan, plan_g_per_h: rate } = read;
  const title = rate == null ? "Verpflegungsplan" : `Verpflegungsplan · ${AppFormat.number(rate, { digits: 0 })} g/h`;
  let action;
  if (plan) action = messageActionButton("edit", "Verpflegungsplan bearbeiten");
  else action = h("button", { type: "button", className: "secondary-button" }, "Plan anlegen");
  action.addEventListener("click", () => openNutritionRaceEditor(read));
  const note = nutritionRaceNote(read);
  const steps = plan?.items || [];
  return h("div", "nutrition-race-plan",
    h("div", "nutrition-race-head", h("h4", null, plan ? title : "Verpflegungsplan"), action),
    steps.length ? h("table", "nutrition-race-table",
      h("thead", null, h("tr", null, ["Minute", "Produkt", "KH g", "ml"].map((name) => h("th", { scope: "col" }, name)))),
      h("tbody", null, steps.map((step) => h("tr", null, h("td", null, String(step.minute).replace("-", "−")), h("td", null, step.product), h("td", null, nutritionNumber(step.carbs_g)), h("td", null, nutritionNumber(step.volume_ml)))))) : null,
    note ? h("p", "nutrition-fuelling-detail", note) : null,
    nutritionRaceCaffeine(read.caffeine));
}

function nutritionRaceCard(read) {
  const { race, plan } = read;
  const when = [nutritionRaceDay(race.date, true), plan?.start_time, nutritionHourMinute(plan?.duration_s)].filter(Boolean).join(" · ");
  return h("section", { className: "analysis-chart-card nutrition-race-card", dataset: { raceCard: "" } },
    verlaufHead(`Rennwoche: ${race.name}`, when),
    read.loading.map((day) => nutritionRaceLoadingRow(day, read.weight_kg)),
    nutritionRaceFoods(read.loading_foods),
    nutritionRaceMealRow(read),
    nutritionRacePlanSection(read));
}

// The diary's one line in race week: it opens the card in the Verpflegung tab.
function nutritionRacePointer(race) {
  return h("a", { className: "secondary-button nutrition-race-pointer", href: "#nutrition/fuelling" }, h("span", null, `Rennwoche: ${race.name}`), h("span", { "aria-hidden": "true" }, "→"));
}

function drawNutritionRace(read) {
  nutritionRaceRead = read;
  document.querySelector("#nutritionRace").replaceChildren(...(read.race ? [nutritionRaceCard(read)] : []));
  document.querySelector("#nutritionRacePointer").replaceChildren(...(read.race ? [nutritionRacePointer(read.race)] : []));
}

// A read that arrives while the editor is open leaves the editor as it is.
function renderNutritionRace(read) {
  if (document.querySelector("#nutritionRace form")) nutritionRaceRead = read;
  else drawNutritionRace(read);
}

// Read once per diary or Verpflegung load: the cached read shows at once, the card stays as it was when this read fails.
async function loadNutritionRace(isCurrent) {
  const cacheEpoch = viewCacheEpoch;
  showCachedNutritionView(NUTRITION_RACE_PATH, renderNutritionRace);
  try {
    const read = await api(NUTRITION_RACE_PATH);
    if (!isCurrent()) return;
    renderNutritionRace(read);
    rememberViewCache(NUTRITION_RACE_PATH, read, cacheEpoch);
  } catch { /* the diary shows its meals */ }
}

async function refreshNutritionRace() {
  const cacheEpoch = viewCacheEpoch;
  const read = await api(NUTRITION_RACE_PATH);
  drawNutritionRace(read);
  rememberViewCache(NUTRITION_RACE_PATH, read, cacheEpoch);
}

// "3:30" for the plan's seconds.
function nutritionRaceHourMinute(seconds) {
  return nutritionHourMinute(seconds).replace(/ h$/, "");
}

// "3:30" to seconds; "" is unknown (null).
function nutritionRaceDuration(text) {
  const value = text.trim();
  if (!value) return null;
  const match = /^(\d{1,2}):([0-5]\d)$/.exec(value);
  if (!match || match[1] === "0" && match[2] === "00") throw new Error("Die Dauer als H:MM angeben, zum Beispiel 3:30.");
  return Number(match[1]) * 3600 + Number(match[2]) * 60;
}

// The plan as the server takes it from the form's values; a step keeps the milliliters and sodium it was stored with.
// Throws an Error with the reason in German.
function nutritionRacePayload(read, { start, duration, rows }) {
  return {
    race_date: read.race.date,
    // A calendar race without a usable name still gets a plan.
    race_name: String(read.race.name || "").replace(/[\u0000-\u001f]/g, " ").trim() || "Rennen",
    start_time: start || null,
    duration_s: nutritionRaceDuration(duration),
    target_carbs_g_per_h: read.plan?.target_carbs_g_per_h ?? null,
    items: rows.map(nutritionRaceItem).filter(Boolean),
  };
}

// One form row as a plan step; null for a blank row.
function nutritionRaceItem(row) {
  const [minute, product, carbs] = [row.minute, row.product, row.carbs].map((value) => value.trim());
  if (!minute && !product && !carbs) return null;
  if (!/^[-−]?\d+$/.test(minute)) throw new Error("Die Minute ist eine ganze Zahl, zum Beispiel -15 oder 30.");
  if (!product) throw new Error("Jeder Schritt braucht ein Produkt.");
  const grams = carbs ? Number(carbs.replace(",", ".")) : null;
  if (grams !== null && !Number.isFinite(grams)) throw new Error("KH g ist eine Zahl.");
  const base = row.base || {};
  const kept = Object.fromEntries(NUTRITION_RACE_BASE_KEYS.filter((key) => base[key] != null).map((key) => [key, base[key]]));
  // The product link stays only while the step's product is the one it was made for.
  if (base.product_id != null && base.product === product) kept.product_id = base.product_id;
  return { minute: Number.parseInt(minute.replace("−", "-"), 10), product, ...kept, ...(grams === null ? {} : { carbs_g: grams }) };
}

function nutritionRaceStepRow(step = null) {
  const field = (label, value, mode) => h("input", { type: "text", inputMode: mode, value, "aria-label": label, autocomplete: "off" });
  const row = h("div", "nutrition-race-step",
    // A plain text keyboard: a phone's number pad has no minus (Fable on #4913).
    field("Minute", step ? String(step.minute) : "", "text"),
    field("Produkt", step?.product ?? "", "text"),
    field("KH g", step?.carbs_g == null ? "" : String(step.carbs_g), "decimal"),
    h("button", { type: "button", className: "icon-button", "aria-label": "Schritt entfernen" }, "×"));
  if (step) nutritionRaceBases.set(row, step);
  row.querySelector("button").addEventListener("click", () => row.remove());
  return row;
}

function nutritionRaceFormValues(form) {
  return {
    start: form.elements.start.value,
    duration: form.elements.duration.value,
    rows: [...form.querySelectorAll(".nutrition-race-step")].map((row) => {
      const [minute, product, carbs] = [...row.querySelectorAll("input")].map((input) => input.value);
      return { minute, product, carbs, base: nutritionRaceBases.get(row) };
    }),
  };
}

async function saveNutritionRacePlan(form, read) {
  const status = form.querySelector(".nutrition-race-status");
  const save = form.querySelector(".push-button");
  let payload;
  try { payload = nutritionRacePayload(read, nutritionRaceFormValues(form)); } catch (error) { status.textContent = error.message; return; }
  setSaving(save, true);
  try {
    const result = await api(NUTRITION_RACE_PLAN_PATH, { method: "POST", body: JSON.stringify(payload) });
    // The save is committed: a failed re-read never turns it into an error.
    await refreshNutritionRace().catch(() => {});
    showNutritionReceipt(document.querySelector("#nutritionFuellingStatus"), result.change ? "Verpflegungsplan gespeichert." : "Verpflegungsplan unverändert.", result.change, () => refreshNutritionRace().catch(() => {}));
  } catch (error) {
    setSaving(save, false);
    status.textContent = `Verpflegungsplan konnte nicht gespeichert werden: ${error.message}`;
  }
}

// Deleting a plan stays in the app (athlete, #4913): confirmed, then the receipt's undo puts it back.
async function deleteNutritionRacePlan(form, plan) {
  const status = form.querySelector(".nutrition-race-status");
  if (!await requestConfirmation(`Der Verpflegungsplan für ${plan.race_name} wird gelöscht.`, { title: "Verpflegungsplan löschen?", danger: true, confirmLabel: "Löschen" })) return;
  try {
    const result = await api(`${NUTRITION_RACE_PLAN_PATH}/delete`, { method: "POST", body: JSON.stringify({ race_date: plan.race_date }) });
    await refreshNutritionRace().catch(() => {});
    showNutritionReceipt(document.querySelector("#nutritionFuellingStatus"), "Verpflegungsplan gelöscht.", result.change, () => refreshNutritionRace().catch(() => {}));
  } catch (error) {
    status.textContent = `Verpflegungsplan konnte nicht gelöscht werden: ${error.message}`;
  }
}

// The editor takes the place of the card's plan section.
function openNutritionRaceEditor(read) {
  const plan = read.plan;
  const rows = h("div", "nutrition-race-steps", (plan?.items?.length ? plan.items : [null]).map(nutritionRaceStepRow));
  const add = h("button", { type: "button", className: "secondary-button" }, "+ Schritt");
  const cancel = h("button", { type: "button", className: "secondary-button" }, "Abbrechen");
  const remove = plan ? messageActionButton("trash", "Verpflegungsplan löschen") : null;
  const form = h("form", { className: "nutrition-race-plan", noValidate: true },
    h("h4", null, plan ? "Verpflegungsplan bearbeiten" : "Verpflegungsplan anlegen"),
    h("div", "nutrition-race-fields",
      h("label", null, "Start", h("input", { type: "time", name: "start", value: plan?.start_time ?? "" })),
      h("label", null, "Dauer", h("input", { type: "text", name: "duration", placeholder: "3:30", value: plan?.duration_s ? nutritionRaceHourMinute(plan.duration_s) : "" }))),
    h("div", { className: "nutrition-race-labels", "aria-hidden": "true" }, h("span", null, "Minute"), h("span", null, "Produkt"), h("span", null, "KH g"), h("span")),
    rows,
    h("div", "nutrition-race-actions", add, h("button", { type: "submit", className: "push-button" }, "Speichern"), cancel, remove),
    h("output", "tab-sync-detail nutrition-race-status"));
  remove?.addEventListener("click", () => { void deleteNutritionRacePlan(form, plan); });
  add.addEventListener("click", () => { const row = nutritionRaceStepRow(); rows.append(row); row.querySelector("input").focus(); });
  cancel.addEventListener("click", () => drawNutritionRace(nutritionRaceRead));
  form.addEventListener("submit", (event) => { event.preventDefault(); void saveNutritionRacePlan(form, read); });
  document.querySelector("#nutritionRace .nutrition-race-plan").replaceWith(form);
  form.querySelector("input").focus();
}
