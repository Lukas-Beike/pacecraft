function bodyEditButton(label, open) {
  const button = messageActionButton("edit", label);
  button.addEventListener("click", () => void open());
  return button;
}

// The energy goal (#3547) sits with the body values; the diary's "Offene Kalorien" price it.
const ENERGY_GOAL_NAMES = { lose: "Abnehmen", hold: "Halten", build: "Aufbauen" };

const ENERGY_GOAL_KCAL_LABELS = { lose: "Defizit pro Tag (kcal)", build: "Überschuss pro Tag (kcal)" };

// kcal per kg of body weight as the energy view prices it (#3618): the rule of thumb's 70 % fat at
// 9,441 and 30 % lean at 1,816 kcal/kg, or the read's blended share once the deficit card has one.
const PRIOR_KCAL_PER_KG = 7154;

function energyGoalText(profile) {
  const name = ENERGY_GOAL_NAMES[profile?.energy_goal];
  if (!name) return "nicht gesetzt";
  if (profile.energy_goal === "hold") return name;
  // A lose goal is balanced over the week around key sessions and competitions (#4580).
  return `${name}, ${profile.energy_goal_kcal} kcal/Tag${profile.energy_goal === "lose" ? ", Wochenausgleich" : ""}`;
}

function energyGoalRow() {
  return h("tr", { id: "energyGoalRow", dataset: { metric: "energy_goal" } }, h("th", { scope: "row" }, "Energieziel"),
    h("td", null, energyGoalText(state.data?.profile)), h("td", null, bodyEditButton("Energieziel festlegen", openEnergyGoalDialog)));
}

// Meals and snacks per day for Claude's meal plans (#5010), by day type, under the energy goal.
const MEAL_COUNT_FIELDS = ["meals_training", "snacks_training", "meals_rest", "snacks_rest"];

function mealCountText(profile) {
  const snackText = (snacks) => {
    if (!snacks || snacks === "0") return "";
    return ` + ${snacks} ${snacks === "1" ? "Snack" : "Snacks"}`;
  };
  const day = (label, meals, snacks) => {
    if (!meals && !snacks) return "";
    return `${label} ${meals || "–"}${snackText(snacks)}`;
  };
  const parts = [day("Training", profile?.meals_training, profile?.snacks_training), day("Ruhe", profile?.meals_rest, profile?.snacks_rest)].filter(Boolean);
  return parts.length ? parts.join(" · ") : "nicht gesetzt";
}

function mealCountRow() {
  return h("tr", { id: "mealCountRow", dataset: { metric: "meal_count" } }, h("th", { scope: "row" }, "Mahlzeiten pro Tag"),
    h("td", null, mealCountText(state.data?.profile)), h("td", null, bodyEditButton("Mahlzeiten pro Tag festlegen", openMealCountDialog)));
}

// "Mahlzeitenvorschläge" (#5085): one tap turns the draft meals off or on again, with "Rückgängig"; off keeps the
// drafts but hides them, and Claude cannot plan new ones.
function mealDraftsRow() {
  const on = state.data?.profile?.meal_drafts !== "off";
  const input = h("input", { type: "checkbox", checked: on, "aria-label": "Mahlzeitenvorschläge" });
  input.addEventListener("change", () => void saveMealDrafts(input));
  return h("tr", { id: "mealDraftsRow", dataset: { metric: "meal_drafts" } }, h("th", { scope: "row" }, "Mahlzeitenvorschläge"),
    h("td", { colSpan: 2 }, h("label", "chip", input, h("span", null, on ? "An" : "Aus"))));
}

function redrawMealDraftsRow() {
  const row = document.querySelector("#mealDraftsRow");
  if (row) row.replaceWith(mealDraftsRow());
}

async function saveMealDrafts(input) {
  input.disabled = true;
  try {
    const change = await saveProfilePatch({ meal_drafts: input.checked ? "" : "off" });
    redrawMealDraftsRow();
    showProfileReceipt(input.checked ? "Mahlzeitenvorschläge an." : "Mahlzeitenvorschläge aus.", change, redrawMealDraftsRow);
  } catch (error) {
    input.checked = !input.checked;
    input.disabled = false;
    toast(error.message, true);
  }
}

let mealCountDialogBound = false;

function openMealCountDialog() {
  const form = document.querySelector("#mealCountDialogForm");
  if (!mealCountDialogBound) {
    mealCountDialogBound = true;
    form.addEventListener("submit", (event) => { event.preventDefault(); void saveMealCount(form); });
    document.querySelector("#mealCountDialogCancel").addEventListener("click", () => document.querySelector("#mealCountDialog").close());
  }
  const profile = state.data?.profile || {};
  for (const name of MEAL_COUNT_FIELDS) form.elements[name].value = profile[name] || "";
  document.querySelector("#mealCountDialogStatus").textContent = "";
  setSaving(document.querySelector("#mealCountDialogSave"), false);
  document.querySelector("#mealCountDialog").showModal();
}

// A Körper dialog's profile save (#5024): the saved profile without its receipt, and the toast with
// "Rückgängig", which takes the save back through the change history and draws the profile again.
async function saveProfilePatch(patch) {
  const { change, ...saved } = await api("/api/profile", { method: "PUT", body: JSON.stringify(patch) });
  if (state.data) state.data.profile = saved;
  return change;
}

function showProfileReceipt(message, change, redraw) {
  toast(message);
  if (!change?.id) return;
  const undo = h("button", { type: "button", className: "message-undo" }, "Rückgängig");
  undo.addEventListener("click", async () => {
    setSaving(undo, true);
    try {
      await api("/api/change-history/undo", { method: "POST", body: JSON.stringify({ change_id: change.id, expected_current_hash: change.after_hash }) });
    } catch (error) {
      setSaving(undo, false);
      toast(error.message, true);
      return;
    }
    // The undo is done; a failed reload is no undo failure, and a second tap would only be refused.
    try {
      const { profile } = await api("/api/profile");
      if (state.data) state.data.profile = profile;
    } catch {
      toast("Zurückgenommen, die Ansicht konnte nicht neu geladen werden.", true);
      return;
    }
    redraw();
    toast("Zurückgenommen.");
  });
  document.querySelector("#toast")?.append(undo);
  clearTimeout(toast.timer);
  toast.timer = setTimeout(hideToast, 10000);
}

function redrawMealCountRow() {
  const row = document.querySelector("#mealCountRow");
  if (row) row.replaceWith(mealCountRow());
}

async function saveMealCount(form) {
  const button = document.querySelector("#mealCountDialogSave");
  setSaving(button, true);
  try {
    const patch = Object.fromEntries(MEAL_COUNT_FIELDS.map((name) => [name, form.elements[name].value.trim()]));
    const change = await saveProfilePatch(patch);
    document.querySelector("#mealCountDialog").close();
    redrawMealCountRow();
    showProfileReceipt("Mahlzeiten pro Tag gespeichert.", change, redrawMealCountRow);
  } catch (error) {
    document.querySelector("#mealCountDialogStatus").textContent = error.message;
    setSaving(button, false);
  }
}

// "Offene Kalorien" (#3547, #3703) head the diary's energy card: the outlined source's day total
// with the goal, less what was eaten; without a goal a link to the goal row in Körper.
// A day with a plan names a row on the total so far "bis jetzt" (#5069, #5109), as "Tag mit Plan" holds the row "mit Plan" (#5085).
function energyPlanRow(read) {
  const day = nutritionShownDay;
  return day?.date === read.day && Boolean(day.drafts?.length && energyPlanGoal(day.plan));
}

function energyGoalStrip(read, plan = false) {
  const goal = read.goal;
  if (!goal) {
    // The dialog opens in place: the diary stays under it, and the card is priced again after the save (#3930).
    const link = h("button", { type: "button", className: "secondary-button" }, "Ziel festlegen");
    link.addEventListener("click", openEnergyGoalDialog);
    return h("p", { className: "energy-goal", dataset: { energyGoal: "none" } }, link);
  }
  if (goal.remaining_kcal == null) return h("p", { className: "energy-goal muted", dataset: { energyGoal: "pending" } }, "Noch kein Tagesverbrauch für dein Ziel");
  const kcal = (value) => `${formatWhole(value)} kcal`;
  const left = goal.remaining_kcal < 0 ? `${kcal(-goal.remaining_kcal)} über Ziel` : kcal(goal.remaining_kcal);
  const target = Math.max(goal.target_kcal, 1);
  const wording = { lose: "Defizit", build: "Überschuss" }[goal.goal];
  // Today the target is the expected day end, without one the total so far (#5109).
  const basis = goal.basis ?? (read.day_partial ? "so_far" : "day");
  const aimLabel = { expected: "Ziel heute ≈", so_far: "Ziel bis jetzt" }[basis] || "Ziel heute";
  const aim = [aimLabel, formatWhole(goal.target_kcal), wording && `· ${wording} ${formatWhole(goal.effective_kcal ?? goal.goal_kcal)}`].filter(Boolean).join(" ");
  const reason = energyReasonText(goal);
  const title = plan && basis === "so_far" ? "Offene Kalorien bis jetzt" : "Offene Kalorien";
  const label = reason ? h("span", "energy-goal-label", h("span", null, title), h("small", null, reason)) : h("span", null, title);
  // The day's deficit puts its energy availability under 30 kcal/kg FFM (#4580); it only informs.
  const below = goal.week?.days?.find((day) => day.date === read.day)?.below_30;
  return h("div", { className: goal.remaining_kcal < 0 ? "energy-goal is-over" : "energy-goal", dataset: { energyGoal: goal.goal } },
    h("p", null, label, h("strong", null, left)),
    h("progress", { max: String(target), value: String(Math.min(goal.eaten_kcal, target)), "aria-label": "Gegessen von deinem Ziel" }),
    h("ul", "energy-goal-items", h("li", null, `gegessen ${formatWhole(goal.eaten_kcal)}`), h("li", null, aim)),
    below ? h("small", { className: "energy-note", dataset: { energyNote: "below30" } }, "Energieverfügbarkeit unter 30") : null);
}

// "Offene Kalorien mit Plan" heads the closed "Tag mit Plan" (#5085): the whole day's target less eaten and planned,
// "Ziel ganzer Tag" as in its tiles; over the target its bar turns orange. Null without a known total and target.
function energyPlanGoal(plan) {
  const check = plan?.against_targets?.kcal;
  if (check?.value == null || !check.target) return null;
  const kcal = (value) => `${formatWhole(value)} kcal`;
  const rest = check.target - check.value;
  const eaten = plan.eaten?.kcal;
  const planned = plan.proposed?.kcal;
  const items = eaten == null || planned == null ? [] : [h("li", null, `gegessen ${formatWhole(eaten)} + geplant ${formatWhole(planned)}`)];
  return h("div", { className: rest < 0 ? "energy-goal is-over" : "energy-goal", dataset: { energyPlan: "" } },
    h("p", null, h("span", null, "Offene Kalorien mit Plan"), h("strong", null, rest < 0 ? `${kcal(-rest)} über Ziel` : kcal(rest))),
    h("progress", { max: String(check.target), value: String(Math.min(check.value, check.target)), "aria-label": "Gegessen und geplant von deinem Ziel für den ganzen Tag" }),
    h("ul", "energy-goal-items", ...items, h("li", null, `Ziel ganzer Tag ${formatWhole(check.target)}`)));
}

// Why a day of a lose goal takes no deficit: the day before a key session or before a competition (#4580).
function energyProtectionText(reason) {
  if (reason?.kind === "key_session_tomorrow") return `morgen ${reason.unit?.name || "Schlüsseleinheit"}`;
  if (reason?.kind !== "competition") return null;
  return reason.in_days === 1 ? "Wettkampf morgen" : `Wettkampf in ${reason.in_days} Tagen`;
}

// The line under "Offene Kalorien" (#4580): why today's deficit differs from the set one; lose goal only.
function energyReasonText(goal) {
  if (goal.goal !== "lose") return null;
  const protectedText = energyProtectionText(goal.reason);
  if (protectedText) return `kein Defizit · ${protectedText}`;
  const aim = `${formatWhole(goal.effective_kcal ?? goal.goal_kcal)} Defizit`;
  return { availability: `${aim} · gekappt`, balance: `${aim} · Ausgleich` }[goal.reason?.kind] || null;
}

// "2.770 statt 3.500 · Ø 396 pro Tag" when a cap held the week's deficit down, else "3.500 · Ø 500 pro Tag".
function energyWeekSummary(week, goalKcal) {
  const sum = week.days.reduce((total, day) => total + day.deficit_kcal, 0);
  const total = week.capped ? `${formatWhole(sum)} statt ${formatWhole(goalKcal * week.days.length)}` : formatWhole(sum);
  return `${total} · Ø ${formatWhole(week.mean_kcal)} pro Tag`;
}

const ENERGY_WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];

// One day of the week strip: a bar for its deficit up to the cap mark at 1.5 times the set one; a protected
// day is hatched and names its reason, a day held down by the energy availability floor is orange (#4580).
function energyWeekRow(day, index, goalKcal) {
  const cap = goalKcal * 1.5;
  const held = !day.protected && (day.reason?.kind === "availability" || day.deficit_kcal >= cap);
  const fill = day.deficit_kcal > 0 ? h("span", { className: `energy-week-fill${held ? " is-cap" : ""}`, style: { width: `${Math.min(100, (day.deficit_kcal / cap) * 100)}%` } }) : null;
  const inside = day.protected ? h("span", "energy-week-in", energyProtectionText(day.reason)) : null;
  return h("li", { className: day.protected ? "is-protected" : "", dataset: { date: day.date } },
    h("span", "energy-week-day", `${ENERGY_WEEKDAYS[index]} `, h("small", null, deficitDay(day.date))),
    h("span", "energy-week-track", fill, inside),
    h("strong", null, formatWhole(day.deficit_kcal)),
    day.below_30 && !day.protected ? h("small", "energy-week-sub", "Energieverfügbarkeit unter 30") : null);
}

// "Defizit der Woche" (#4580): the seven days of the shown day's week with their own deficit.
function energyWeekCard(read) {
  const week = read.goal?.week;
  if (read.goal?.goal !== "lose" || !week?.days?.length) return null;
  const goalKcal = read.goal.goal_kcal;
  // Closed it names the week's sum; each row carries its own date.
  return diaryFold("energyWeek", "Defizit der Woche", energyWeekSummary(week, goalKcal),
    h("ul", "energy-week", week.days.map((day, index) => energyWeekRow(day, index, goalKcal))));
}

const ENERGY_INSUFFICIENT = { intake_days: "unter 14 vollständige Ernährungstage", weighins: "unter 8 Wiegungen", weight_span: "Wiegungen über weniger als 21 Tage", logged_span: "erfasste Tage über weniger als 21 Tage" };

const ENERGY_STEP_SOURCES = { walks: "aus Gehen", height: "aus Körpergröße" };

let energyRead = null;

let energyRequest = null;

let energyGeneration = 0;

// The diary day the read holds (#3395); a picked other day reads again.
let energyReadDay = null;

let energyReadPeriod = null;

// A reset also drops the read in flight, so its answer from before a skinfold save is not shown (Gitar, #3180).
function resetEnergy() {
  energyRead = null;
  energyRequest = null;
  energyGeneration += 1;
}

function energyDay() {
  return document.querySelector("#nutritionDate")?.value || "";
}

// Only Verlauf's 6 and 12 Monate ask for `period=182d` or `period=365d`, whose own read no other request pays for (#3711).
function loadEnergy(day = energyDay(), period = null) {
  if (energyRequest) return;
  const generation = energyGeneration;
  energyReadDay = day;
  energyReadPeriod = period;
  const query = [day && `date=${day}`, period && `period=${period}`].filter(Boolean).join("&");
  energyRequest = api(query ? `/api/body/energy?${query}` : "/api/body/energy")
    .then((read) => { if (generation === energyGeneration) energyRead = read; })
    .catch(() => { if (generation === energyGeneration) energyRead = { failed: true }; })
    .finally(() => {
      if (generation !== energyGeneration) return;
      energyRequest = null;
      renderBodyAnalysis(state.data?.body_history);
      renderDiaryEnergy();
      renderNutritionFit();
    });
}

// A band shows as its low and high end (#3478); a kcal value is never negative, so the low end stops at 0.
function energyKcalRange(value, band) {
  return [Math.max(0, value - band), value + band].map((kcal) => formatWhole(kcal));
}

// The span "low–high" on its own line under the estimate, read out as "zwischen … und … kcal".
function energyKcalSpan(value, band) {
  const [low, high] = energyKcalRange(value, band);
  return h("small", "energy-span", h("span", { "aria-hidden": "true" }, `${low}–${high}`), h("span", "sr-only", `zwischen ${low} und ${high} kcal`));
}

function energyKcal(value, band) {
  if (value == null) return "–";
  return band == null ? formatWhole(value) : h("span", null, formatWhole(value), energyKcalSpan(value, band));
}

// NEAT's inputs (#3255), so an outlier in steps or step length can be checked.
function energyNeatInputs(neat) {
  if (!neat) return "";
  const parts = [`Schritte & Treppen aus ${formatWhole(neat.steps_per_day)} Schritten/Tag, davon ${formatWhole(neat.session_steps_per_day)} in Einheiten abgezogen`];
  if (neat.step_length_m != null) parts.push(`Schrittlänge ${analysisValue(neat.step_length_m, "m")} (${ENERGY_STEP_SOURCES[neat.step_length_source] || neat.step_length_source})`);
  if (neat.floors_per_day != null) parts.push(`${analysisValue(neat.floors_per_day, "Etagen")} ohne Einheiten`);
  return parts.join(", ");
}

// The formulas' body fat: skinfold, else entered, else a device or scale (#3362, #3640).
function energyBodyText(body) {
  if (!body) return "Ohne Körperfettwert der letzten 90 Tage keine Formelwerte";
  const source = body.date ? `${body.label} vom ${dateLabel(body.date)}` : body.label;
  return `KFA ${analysisValue(body.body_fat_pct, "%")} (${source}), fettfreie Masse ${analysisValue(body.lean_mass_kg, "kg")}`;
}

// How the values come about sits behind one small "i": the basis, the formulas and NEAT's inputs
// (athlete decisions 2026-11-16, #3252 and #3255); no helper text stays under the table.
let energyInfoId = 0;

// The bias of meals flagged as estimated, per entry (#3195, M12's allowed wording), once it exists.
function energyBiasText(flagged) {
  if (flagged?.bias_pct == null) return "";
  const direction = flagged.bias_pct >= 0 ? "höher" : "niedriger";
  return `Geschätzte Mahlzeiten wirken im Mittel ${formatWhole(Math.abs(flagged.bias_pct))} % ${direction} als erfasst (± ${formatWhole(flagged.bias_band_pct)} %)`;
}

const ENERGY_DAY_NOTE = "Verbrauch des gewählten Tages, heute bis jetzt, in kcal/Tag, der Quelle, die dein Gewicht am besten trifft (Vergleich im Verlauf); Sport 0 ohne Einheit, Verdauung nur mit erfassten Mahlzeiten; Offene Kalorien = Tag gesamt, heute Tag inkl. Plan, − Gegessenes; das Defizit des Zeitraums steht im Verlauf";

// The same small info icon as the chart groups (Analyse › Laufen › Entwicklung, #3336).
function energyInfoButton(label, text) {
  const button = h("button", { type: "button", className: "analysis-legend-info analysis-info-icon", "aria-label": label }, "i");
  const info = h("div", { className: "analysis-info-tooltip", id: `energy-info-${++energyInfoId}` }, text);
  bindAnalysisPopover(button, info);
  return [button, info];
}

// What the numbers are, where they come from and how sure they are, one short line each (athlete decision, #3930).
function energyInfoItems(read) {
  const { basis, body } = read;
  const data = basis.insufficient ? `Datenbasis zu gering (${ENERGY_INSUFFICIENT[basis.insufficient] || basis.insufficient})` : `${basis.complete_days} von ${basis.days} Tagen vollständig`;
  const activity = [energyNeatInputs(basis?.neat), energyStandNote(read.wellness)].filter(Boolean).join(" · ");
  const uncertainty = ["Bänder nominal 95 %, ohne Fehler beim Erfassen des Essens",
    "Ruhe aus deinen Daten ist ein Rest (Gesamt − eigene Aktivität − Verdauung) und trägt deren Fehler mit",
    energyTefNote(read), energyBiasText(read.flagged)].filter(Boolean).join(" · ");
  const row = read.rows.find((item) => item.source === read.outlined);
  // The source's name stands here, not as a line under the rows; a learned term still on trial says so here (#4723).
  const source = [row?.split ? energySourceName(row) : "", `Formeln: Ruhe + eigene Aktivität + Verdauung · ${energyBodyText(body)}`].filter(Boolean).join(" · ");
  const trial = row?.split?.learned_provisional ? "vorläufig, bis ein Wert die Prüfung besteht" : "";
  return [["Was", ENERGY_DAY_NOTE], ["Daten", `Aus deinen Daten: ${data}`],
    ["Quelle", source], ["Übriger Alltag", trial], ["Aktivität", activity], ["Unsicherheit", uncertainty]]
    .filter(([, text]) => text);
}

function energyInfo(read) {
  const list = h("ul", "energy-info-list", energyInfoItems(read).map(([what, text]) => h("li", null, h("strong", null, `${what}: `), text)));
  return energyInfoButton("Energieverbrauch: Informationen", list);
}

// Split A (athlete decision 2026-11-16): one stacked bar for the outlined source, a row per part.
const ENERGY_PARTS = [["resting_kcal", "resting", "Ruhe"], ["neat_kcal", "neat", "Schritte & Treppen"], ["sport_kcal", "sport", "Sport"], ["tef_kcal", "tef", "Verdauung"]];

// A formula row's learned term follows its Schritte & Treppen (#3577), "vorläufig" until the
// athlete takes over a qualified term (#3723).
const ENERGY_LEARNED = ["learned_kcal", "learned", "Übriger Alltag"];

function energyRowParts(split) {
  const [resting, neat, ...rest] = ENERGY_PARTS;
  if (split?.learned_kcal == null) return [resting, neat, ...rest];
  const [key, part, label] = ENERGY_LEARNED;
  // "vorläufig" stands in the info text, not in the row (athlete decision, #4723).
  return [resting, neat, [key, part, label], ...rest];
}

// The learned term under the card (#3577): offered with "Übernehmen" until the athlete
// takes them over (a profile date, receipt and undo); afterwards the date. "Noch nicht" stores nothing.
const ENERGY_LEARNED_FORMULAS = [["katch_mcardle", "Katch-McArdle"], ["cunningham", "Cunningham"]];

let energyLearnedDeferred = false;

function energyLearnedLine(read) {
  const learned = read.learned_everyday;
  if (!learned) return null;
  const fits = ENERGY_LEARNED_FORMULAS.filter(([key]) => learned[key]);
  const head = h("strong", null, "Übriger Alltag");
  // #3723: without an estimate it is not learned and counts 0; with one, the row shows it
  // "vorläufig", so the line has nothing to add until a term qualifies (#3689).
  if (!fits.length) return h("div", { className: "energy-learned", dataset: { learned: "pending" } }, h("p", null, head, " noch nicht gelernt"));
  if (!fits.some(([key]) => learned[key].qualified)) return null;
  const windows = Math.max(...fits.map(([key]) => learned[key].windows));
  if (learned.checked) {
    return h("div", { className: "energy-learned", dataset: { learned: "checked" } }, h("p", null, head, ` übernommen am ${dateLabel(learned.checked)}`, h("br"),
      h("small", null, `aus ${windows} Fenstern, wird mit jedem Fenster genauer`)));
  }
  // A term may be negative, a reduction (#3689), so its span is not clamped at 0.
  const span = ({ kcal, band_kcal: band }) => [kcal - band, kcal + band].map((value) => formatWhole(value)).join("–");
  const values = fits.map(([key, label], index) => `${label} ${energyFitSigned(learned[key].kcal)}${index ? "" : " kcal/Tag"} (${span(learned[key])})`).join(" · ");
  const line = h("div", { className: "energy-learned", dataset: { learned: "offered" } }, h("p", null, head, ` aus ${windows} Fenstern`, h("br"), h("small", null, values)));
  if (energyLearnedDeferred) return line;
  const take = h("button", { type: "button", className: "push-button" }, "Übernehmen");
  const later = h("button", { type: "button", className: "secondary-button" }, "Noch nicht");
  take.addEventListener("click", () => void saveLearnedCheck(todayIso(), take));
  later.addEventListener("click", () => {
    energyLearnedDeferred = true;
    // The shown read is kept by renderDiaryEnergy; the card must be built again (Gitar).
    const slot = document.querySelector("#nutritionEnergy");
    if (slot) slot.energyShown = null;
    renderDiaryEnergy();
  });
  line.append(h("div", "actions", take, later));
  return line;
}

// The check is a profile patch with a receipt and undo; the diary's energy read is priced again with it.
async function saveLearnedCheck(day, button) {
  setSaving(button, true);
  try {
    await saveProfilePatch({ learned_everyday_checked: day });
    resetEnergy();
    renderDiaryEnergy();
    toast(day ? "Übriger Alltag übernommen." : "Übriger Alltag zurückgenommen.");
    if (!day) return;
    const undo = h("button", { type: "button", className: "message-undo" }, "Rückgängig");
    undo.addEventListener("click", () => void saveLearnedCheck("", undo));
    document.querySelector("#toast")?.append(undo);
    clearTimeout(toast.timer);
    toast.timer = setTimeout(hideToast, 10000);
  } catch (error) {
    setSaving(button, false);
    toast(error.message, true);
  }
}

// Garmin's day summary ends early (#3530): the Schritte & Treppen come from it, so the "i" names
// the time, and that a session after it is not in it yet; the row shows the number only (#3719).
function energyStandNote(stand) {
  if (!stand?.as_of) return "";
  return `Schritte & Treppen nach dem letzten Garmin-Abruf, Stand ${stand.as_of}${stand.behind ? ", Garmin hängt hinterher" : ""}`;
}

// Digestion of kcal without macros is estimated (#3617); the "i" says so, not the row (#3719).
function energyTefNote(read) {
  return read.tef_estimated && read.outlined !== "device" ? "Verdauung geschätzt, wo Mahlzeiten keine Makros haben" : "";
}

// One part's value.
function energyPartText(read, row, [key, part]) {
  const split = row.split;
  const pending = row.pending_parts?.includes(part);
  // Schritte & Treppen name Garmin's stand in the row while its summary lags a session or has none yet (#4457).
  const stand = read.wellness?.as_of && (pending || read.wellness.behind) ? ` · Stand ${read.wellness.as_of}` : "";
  const notes = { neat_kcal: stand };
  // The learned term may be negative, a reduction (#3689).
  const value = key === "learned_kcal" ? energyFitSigned(split[key]) : energySplitValue(key, split[key], row.source, pending);
  return `${value}${notes[key] || ""}`;
}

function energySplitBar(split, parts, label) {
  // Only drawn parts spread the bar: a reduction (a negative learned term) has no segment (#3784).
  const total = parts.reduce((sum, [key]) => sum + Math.max(0, split[key] || 0), 0);
  const bar = h("div", { className: "energy-split", role: "img", "aria-label": label });
  for (const [key, part] of parts) {
    if (split[key] == null || split[key] <= 0) continue;
    const segment = h("span", { dataset: { part } });
    segment.style.width = `${(split[key] / total) * 100}%`;
    bar.append(segment);
  }
  return bar;
}

// The formula's name, the device row's label from the read (#3323).
function energySourceName(row) {
  const name = FIT_SOURCE_NAMES[row.source] || row.label || row.source;
  return row.split.learned_kcal == null ? name : `${name} mit übrigem Alltag`;
}

// "Krafttraining 07:10 · 45 min" and the session's net kcal, "–" when it is unpriced.
function energySessionRow(session) {
  const name = [session.label, session.start].filter(Boolean).join(" ") + (session.duration_min ? ` · ${session.duration_min} min` : "");
  return h("li", { className: "energy-session" }, h("span", null, name), h("span", null, session.kcal == null ? "–" : formatWhole(session.kcal)));
}

// The diary's "Verbrauch" (#3703): the outlined source only, as a stacked bar and a row per part,
// then the day total with its band; the comparison of all sources is Verlauf's.
function energyUsage(read) {
  const row = read.rows.find((item) => item.source === read.outlined);
  const head = h("div", "energy-usage-head", h("h3", null, read.day_partial ? "Verbrauch heute (Stand jetzt)" : "Verbrauch"), ...energyInfo(read));
  if (!row?.split) return h("div", { className: "energy-usage" }, head, h("p", "muted", "Noch keine Quelle"));
  const parts = energyRowParts(row.split);
  const texts = parts.map((part) => energyPartText(read, row, part));
  // Under Sport one row per session, the prices summed into it; Garmin's own Sport is not their sum (#4946).
  const sessions = row.source === "device" ? [] : (read.day_sports || []);
  const items = parts.flatMap(([, part, label], index) => [h("li", { dataset: { part } }, h("span", null, label), h("span", null, texts[index])),
    ...(part === "sport" ? sessions.map(energySessionRow) : [])]);
  // A part whose data has not arrived says so in its row and draws no segment (#3784).
  const drawn = parts.filter(([, part]) => !row.pending_parts?.includes(part));
  const bar = energySplitBar(row.split, drawn, parts.map(([, , label], index) => `${label} ${texts[index]}`).join(" · "));
  const total = h("li", { className: "energy-total" }, h("span", null, "Tag gesamt"), h("span", null, energyKcal(row.total_kcal, row.total_band_kcal)));
  // Today's total with the usual steps and digestion and the planned units (#3917); "Offene Kalorien" price it (#5109).
  const expected = read.day_partial && read.expected_total_kcal != null
    ? [h("li", { className: "energy-expected" }, h("span", null, "Tag inkl. Plan"), h("span", null, `≈ ${formatWhole(read.expected_total_kcal)}`))] : [];
  return h("div", { className: "energy-usage" }, head, bar, h("ul", "energy-parts", ...items, total, ...expected, ...(read.day_partial ? energyTomorrowLine(read.tomorrow) : [])));
}

// Tomorrow as "Tag inkl. Plan" is for today (#4591): one collapsed line with its expected total; opened, the
// day's carbohydrate range.
function energyTomorrowLine(plan) {
  if (plan?.expected_total_kcal == null) return [];
  const rows = [plan.carbs_g ? ["Kohlenhydrate", `${plan.carbs_g.map(formatWhole).join("–")} g`] : null].filter(Boolean);
  const summary = h("summary", null, h("span", null, "Morgen inkl. Plan"), h("span", null, `≈ ${formatWhole(plan.expected_total_kcal)}`));
  return [h("li", { className: "energy-expected energy-tomorrow" }, h("details", null, summary, ...rows.map(([label, value]) => h("div", null, h("span", null, label), h("span", null, value)))))];
}

// Energy availability and the weight's loss rate, shown only past their line (#3917); neither blocks anything.
function energyGuardNotes({ energy_availability: availability, loss_rate: loss }) {
  const notes = [];
  if (availability?.below) notes.push(`Energieverfügbarkeit (7 Tage) ${formatWhole(availability.kcal_per_kg_ffm)} kcal/kg FFM · unter ${formatWhole(availability.floor_kcal_per_kg_ffm)}`);
  if (loss?.fast) notes.push(`Gewicht fällt ${AppFormat.number(loss.pct_per_week, { digits: 2 })} %/Woche · schneller als ${formatWhole(loss.limit_pct_per_week)} %`);
  return notes.map((text) => h("small", { className: "energy-note", dataset: { energyNote: "" } }, text));
}

// Digestion comes from the logged meals: without any it is not recorded; Garmin has no such part.
// Today a part whose input has not arrived counts 0 in Tag gesamt and says so (#3494).
function energySplitValue(key, value, source, pending = false) {
  if (pending) return "noch keine Daten";
  if (value != null) return formatWhole(value);
  return key === "tef_kcal" && source !== "device" ? "nicht erfasst" : "–";
}

// The deficit card names how its weight change split into fat and lean mass: the rule of thumb
// blended with the measurements, and their weight in it (athlete decision, #3555).
// The prior follows Forbes' curve at the current fat mass, else the rule of thumb (#3684).
function energyFatSharePrior(share) {
  return share?.prior_source === "forbes" ? "Forbes" : "Faustregel";
}

function energyFatShareRule(share) {
  const prior = `${energyFatSharePrior(share)} ${share.prior_pct} %`;
  return share.measured_pct > 0 ? `${prior}, zu ${share.measured_pct} % gemessen` : prior;
}

// Verlauf's period (athlete decisions, #3704, #3839) is a row of the shared table: the label of the button
// and of every card's title row, the days of the week read.
function verlaufPeriod(key = nutritionHistoryPeriod) {
  return analysisPeriod(key);
}

// The one title row of every Verlauf card: the title (and its "i") left, the period small and muted right.
function verlaufHead(title, period, info = []) {
  return h("div", "verlauf-head", h("h3", null, title), ...info, h("span", "verlauf-period", period));
}

// The distance of a balance per day to the energy goal, as the deficit card's (#3606): within 150 kcal
// "near", within 350 "mid", else "far"; null without a goal or a balance. The aim of a day (`date`) is
// its own deficit from the 28 days' schedule, else the set goal; of a period its `aim_kcal` (#4580).
function verlaufGoalDistance(balance, goal, date = null) {
  if (!goal || balance == null) return null;
  const aim = date ? (goal.day_aims?.[date] ?? goal.goal_kcal) : (goal.aim_kcal ?? goal.goal_kcal);
  const gap = (goal.goal === "build" ? balance : -balance) - aim;
  if (Math.abs(gap) <= 150) return "near";
  return Math.abs(gap) <= 350 ? "mid" : "far";
}

// "Dein Defizit" (#3548) replaces Verlauf's 28-day own row, now for the selected period (#3704): the
// energy per day from the body stores as the hero, the goal marker, the boxes weight and body fat →
// fat → kcal per day, and a short text (the athlete asked for it); the flagged-meal rows are in its "i".
const DEFICIT_UNCERTAINTY = { fat_share: "Fettanteil (Faustregel und Messungen)", weight_scatter: "Schwankungen der Wiegungen", unstable: "Wasser im Gewicht, die Wochen widersprechen sich" };

const DEFICIT_GOAL_STATUS = { in: "✓ im Ziel", under: "unter Ziel", over: "über Ziel" };

function deficitDecimal(value) {
  return AppFormat.number(value, { digits: 1, minDigits: 1 });
}

function deficitSigned(value) {
  const sign = { 1: "+", [-1]: "−" }[Math.sign(value)] || "";
  return `${sign}${deficitDecimal(Math.abs(value))}`;
}

// The hero's 95 % span is signed, not clamped at 0: a deficit's span may reach into a surplus
// (Gitar on #3562), then it reads "−135 bis 335".
function deficitSpan(card) {
  const value = Math.abs(card.deficit_kcal);
  const [low, high] = [value - card.band_kcal, value + card.band_kcal];
  const text = (kcal) => `${kcal < 0 ? "−" : ""}${formatWhole(Math.abs(kcal))}`;
  const shown = low < 0 ? `${text(low)} bis ${text(high)}` : `${text(low)}–${text(high)}`;
  return h("small", "energy-span", h("span", { "aria-hidden": "true" }, shown), h("span", "sr-only", `zwischen ${text(low)} und ${text(high)} kcal`));
}

// The deficit's span with the estimate and, with a goal, its marker on one bar.
function deficitGoalBar(card) {
  const goal = card.goal;
  if (!goal) return [];
  const sign = goal.goal === "build" ? -1 : 1;
  const aim = goal.effective_kcal ?? goal.goal_kcal;
  const target = sign * aim;
  const low = card.deficit_kcal - card.band_kcal;
  const high = card.deficit_kcal + card.band_kcal;
  const min = Math.min(low, target) - 100;
  const max = Math.max(high, target) + 100;
  const at = (value) => `${((value - min) / (max - min)) * 100}%`;
  const mark = (className, left, width) => h("span", { className, style: width ? { left, width } : { left } });
  const noun = goal.goal === "build" ? "Überschuss" : "Defizit";
  const label = goal.goal === "hold" ? "Ziel: Halten" : `Ziel: ${formatWhole(aim)} kcal ${noun}`;
  return [h("div", { className: "energy-deficit-bar", "aria-hidden": "true" },
    mark("energy-deficit-band", at(low), `calc(${at(high)} - ${at(low)})`),
    mark("energy-deficit-mark", at(card.deficit_kcal)),
    mark("energy-deficit-goal", at(target))),
  h("p", { className: "energy-deficit-status", dataset: { goalStatus: goal.status } }, `${label} · ${DEFICIT_GOAL_STATUS[goal.status]}`)];
}

// A day as "07.10.", for the body fat readings' span (#3598).
function deficitDay(iso) {
  return iso ? `${iso.slice(8, 10)}.${iso.slice(5, 7)}.` : "";
}

// "22.10. → 18.11." for a box's span, or null without both days.
function deficitSpanDays(start, end) {
  return start && end ? `${deficitDay(start)} → ${deficitDay(end)}` : null;
}

// The Körperfett box, built like the Gewicht box (athlete decision, #3704): the change, from → to,
// and the readings' own days; only readings of the period are compared (#4037).
function deficitFatBox(card) {
  if (card.fat_pct_start == null) {
    // No reading of the period: the last one stands alone, named, not compared (#4037).
    if (card.fat_last_only && card.fat_pct_end != null) return ["–", `${deficitDecimal(card.fat_pct_end)} %`, `Letzte Messung ${deficitDay(card.fat_date_end)}`];
    return ["–", card.fat_pct_end == null ? "keine Messung" : "nur eine Messung", card.fat_date_end ? `vom ${deficitDay(card.fat_date_end)}` : null];
  }
  const change = Math.round((card.fat_pct_end - card.fat_pct_start) * 10) / 10;
  return [`${deficitSigned(change)} %-Pkt.`, `${deficitDecimal(card.fat_pct_start)} → ${deficitDecimal(card.fat_pct_end)} %`, deficitSpanDays(card.fat_date_start, card.fat_date_end)];
}

// The weight's end is the trend line's; it says "aktuell" when it differs from the chart's last
// weigh-in at the shown precision.
function deficitBoxes(card) {
  // The fitted change, which the fat and kcal boxes take too, not the rounded ends' (#3618).
  const change = card.weight_change_kg;
  // Edge means (the first and last 7 days' weigh-ins, 14 for 3 and 6 months) are marked "Ø" (#3739).
  const mean = card.edge_weighins ? "Ø " : "";
  const current = !mean && card.weight_last_kg != null && deficitDecimal(card.weight_last_kg) !== deficitDecimal(card.weight_end_kg) ? " (aktuell)" : "";
  const box = (kind, title, value, ...notes) => h("li", { dataset: { deficitBox: kind } }, h("small", null, title), h("strong", null, value), ...notes.filter(Boolean).map((note) => h("small", null, note)));
  return h("ol", "energy-deficit-flow",
    box("weight", "Gewicht", `${deficitSigned(change)} kg`, `${mean}${deficitDecimal(card.weight_start_kg)} → ${mean}${deficitDecimal(card.weight_end_kg)} kg${current}`, deficitSpanDays(card.weight_date_start, card.weight_date_end)),
    box("body_fat", "Körperfett", ...deficitFatBox(card)),
    box("fat", "davon Fett", `≈ ${deficitDecimal(Math.abs(card.fat_change_kg))} kg`, card.fat_share ? `≈ ${card.fat_share.share_pct} % · ${energyFatShareRule(card.fat_share)}` : null),
    box("kcal", "pro Tag", `≈ ${formatWhole(Math.abs(card.deficit_kcal))} kcal`, `${formatWhole(Math.abs(card.stored_kcal))} kcal ÷ ${card.span_days} Tage`));
}

// The athlete's words: what changed, what it means per day, and the real expenditure.
// The two facts the boxes lack (athlete decision, #3606): the real expenditure, with the device's
// beside it, and the main source of the uncertainty.
function deficitText(card, deviceLabel) {
  const device = card.device_total_kcal == null ? "" : ` (${deviceLabel || "Gerät"}: ${formatWhole(card.device_total_kcal)})`;
  // The weigh-ins carry the card; the expenditure also needs logged meals ("Nur Waage", #3603).
  // An unstable window is an estimate, not the real expenditure (#3614).
  const kind = card.uncertainty === "unstable" ? "Geschätzter" : "Echter";
  const spent = card.total_kcal == null ? "Echter Verbrauch: braucht erfasste Mahlzeiten." : `${kind} Verbrauch: ≈ ${formatWhole(card.total_kcal)} kcal am Tag${device}.`;
  // The fat share names its prior's source as the box does (#3684).
  let cause = DEFICIT_UNCERTAINTY[card.uncertainty] || card.uncertainty;
  if (card.uncertainty === "fat_share") cause = `Fettanteil (${energyFatSharePrior(card.fat_share)} und Messungen)`;
  return [spent, `Unsicher vor allem: ${cause}.`];
}

// Without logged meals, the intake from weight and activity (#3604): an estimate, never "gegessen"
// as logged, with its span and the last logged window it was calibrated on, or why there is none.
const ESTIMATE_MISSING = {
  calibration: "in den letzten 12 Wochen keine 4 Wochen mit genug erfassten Tagen und Wiegungen",
  calibration_age: "letzte Erfassung zu lange her",
  weight_change: "Gewicht seitdem zu stark verändert",
  activity_change: "Training seitdem zu stark verändert",
  body: "Körperfett fehlt",
  activity: "Aktivität fehlt",
};

function deficitIntake(estimate) {
  if (!estimate) return null;
  const since = estimate.calibration_end ? ` (erfasst bis ${deficitDay(estimate.calibration_end)})` : "";
  if (estimate.kcal == null) return `Geschätzte Aufnahme: keine Schätzung, ${ESTIMATE_MISSING[estimate.missing] || estimate.missing}${since}.`;
  const [low, high] = [estimate.kcal - estimate.band_kcal, estimate.kcal + estimate.band_kcal];
  return `Geschätzte Aufnahme aus Gewicht und Aktivität: ≈ ${formatWhole(estimate.kcal)} kcal am Tag (${formatWhole(low)}–${formatWhole(high)})${since}.`;
}

// The card of Verlauf's selected period (#3704); the flagged-meal rows of the latest 28 days sit
// behind its "i".
function energyDeficitCard(read, key) {
  const card = read?.fit_scale?.[key]?.deficit;
  if (!card) return null;
  const surplus = card.deficit_kcal < 0;
  const deviceLabel = read.rows?.find((row) => row.source === "device")?.label;
  const flagged = energyFlaggedText(read.flagged);
  const [spent, unsure] = deficitText(card, deviceLabel);
  const intake = deficitIntake(read.estimated_intake);
  // The goal's distance class colours the number and the mark (#3606); without a goal they keep theirs.
  const dataset = { energy: "", energyDeficit: card.method, ...(card.goal ? { goalDistance: card.goal.distance } : {}) };
  return h("section", { className: "analysis-chart-card", dataset },
    verlaufHead("Defizit aus Gewicht und Körperfett", verlaufPeriod(key).label, flagged ? energyInfoButton("Verbrauch: Informationen", flagged) : []),
    h("p", "energy-deficit-hero", h("strong", null, `≈ ${formatWhole(Math.abs(card.deficit_kcal))} kcal`),
      h("small", null, surplus ? "pro Tag in die Speicher" : "pro Tag aus den Reserven"),
      deficitSpan(card)),
    ...deficitGoalBar(card), deficitBoxes(card),
    h("p", { className: "energy-deficit-text" }, spent),
    intake ? h("p", { className: "energy-deficit-text", dataset: { estimatedIntake: read.estimated_intake.missing || "" } }, intake) : null,
    ...(card.projection ? [h("p", { className: "energy-deficit-text", dataset: { goalProjection: "" } }, deficitProjection(card.projection)), ...energyGuardNotes(read)] : []),
    h("small", "energy-deficit-uncertainty", unsure));
}

// "bei diesem Tempo ≈ 71,8 kg (± 0,9) am 12.04. · Stadtlauf": the 4 weeks' line run to the next A competition
// (#4593); it informs, it is no target, and the energy availability and loss rate notes stand beside it.
function deficitProjection({ kg, band_kg: band, date, competition }) {
  return `bei diesem Tempo ≈ ${deficitDecimal(kg)} kg (± ${deficitDecimal(band)}) am ${deficitDay(date)} · ${competition}`;
}

// "2.700 (2.500–2.900) kcal" for the text of an "i".
function energyKcalText(total) {
  const [low, high] = energyKcalRange(total.total_kcal, total.total_band_kcal ?? 0);
  return total.total_band_kcal == null ? `${formatWhole(total.total_kcal)} kcal` : `${formatWhole(total.total_kcal)} kcal (${low}–${high})`;
}

// With meals flagged as estimated, the own total without them (only clean windows, #3187 item 14)
// and with the learned correction of the latest 28 days (athlete decision on #3100) sit behind the
// deficit card's "i" (#3704); "" without such meals.
function energyFlaggedText(flagged) {
  if ((flagged?.days ?? 0) <= 0) return "";
  const unflagged = flagged.unflagged;
  // The clean window is an older one than the 28 days beside it, so it names its last day (#3618).
  const label = unflagged?.end ? `ohne geschätzte Tage (bis ${deficitDay(unflagged.end)})` : "ohne geschätzte Tage";
  // Until the bias is narrow enough and seen in independent windows it is not learned (#3616).
  // A learned bias without the latest window's total (too few logged days) shows "–" (Gitar on #3634).
  let corrected = flagged.bias_pct == null ? "noch nicht gelernt" : "–";
  if (flagged.corrected) corrected = energyKcalText(flagged.corrected);
  const clean = unflagged ? energyKcalText(unflagged) : "kein sauberer Zeitraum";
  return `Verbrauch, Ø 28 Tage, ${label}: ${clean} · mit gelernter Korrektur: ${corrected}`;
}

// The read's loading or failure card, or null once it is there; the first call starts the read.
// The diary asks for its day (#3395); Körper's fit does not depend on the day (`null`), so it takes
// any read there is and never shows a diary day's note (Gitar #3423).
// While Verlauf shows 6 or 12 Monate, every read asks for them, so a diary day's read serves both and
// neither resets the other's (Gitar, #3712).
function longPeriodShown() {
  return document.querySelector("#nutritionFitScale") && verlaufPeriod().days > BASE_PERIOD_DAYS ? verlaufPeriod().key : null;
}

function energyPending(day = null, period = null) {
  if (day && day > timezoneDateKey(state.data?.profile?.timezone, new Date())) {
    return h("section", "analysis-chart-card", h("p", "empty", "Tag liegt in der Zukunft"));
  }
  if (energyRead && day !== null && energyReadDay !== day) resetEnergy();
  if (energyRead && period && energyReadPeriod !== period) resetEnergy();
  if (!energyRead) {
    loadEnergy(day ?? "", period ?? longPeriodShown());
    return h("section", "analysis-chart-card", createLoadingState("Energieverbrauch wird geladen…"));
  }
  return energyRead.failed ? h("section", "analysis-chart-card", h("p", "empty", "Energieverbrauch konnte nicht geladen werden.")) : null;
}

// The card sits in the diary in place of the former Garmin expenditure card (#3252).
// "Zählt für dein Modell" (#4922): whether the energy model counts the shown day, and why. The
// choice under it marks the day by hand: "Vollständig" counts it with at least one entry, "Nicht werten"
// never; "Automatisch" leaves it to the rule.
const ENERGY_DAY_MARKS = [[null, "Automatisch"], ["complete", "Vollständig"], ["exclude", "Nicht werten"]];

function energyDayMarkChoice(status) {
  const choice = h("div", { className: "segmented-control energy-day-mark", role: "group", "aria-label": "Wertung des Tages" });
  for (const [mark, label] of ENERGY_DAY_MARKS) {
    const button = h("button", { type: "button", "aria-pressed": String((status.mark ?? null) === mark), disabled: mark === "complete" && !status.entries }, label);
    button.addEventListener("click", () => void saveDiaryDayMark(energyDay() || todayIso(), mark, button));
    choice.append(button);
  }
  return choice;
}

function energyDayStatusCard(read) {
  const status = read?.day_status;
  if (!status) return null;
  const least = status.min_kcal ? `, über ${formatWhole(status.min_kcal)} kcal` : "";
  const reasons = {
    complete: `${status.entries} Einträge${least}`,
    no_entries: "Keine Einträge",
    few_entries: `Nur ${status.entries} Eintrag (mind. ${status.min_entries})`,
    below_rest_share: `Unter ${formatWhole(status.min_kcal)} kcal (70 % von Ruhe + Verdauung)`,
    marked_complete: "Von dir als vollständig markiert",
    marked_exclude: "Von dir als nicht gewertet markiert",
  };
  const fold = diaryFold("energyDayStatus", "Zählt für dein Modell", status.counted ? "ja" : "nein", h("p", null, reasons[status.reason]), energyDayMarkChoice(status));
  fold.dataset.dayStatus = status.reason;
  return fold;
}

// The diary's energy blocks (#5069): `head` stands above "Tag mit Plan" (Offene Kalorien, notes, an offered
// takeover of the learned everyday), `more` under it, each closed with its key value in the title row.
function energyDiaryCards() {
  const pending = energyPending(energyDay());
  if (pending) return { head: [pending], more: [] };
  const learned = energyLearnedLine(energyRead);
  const offered = learned?.dataset.learned === "offered";
  const usage = energyRead.rows.find((item) => item.source === energyRead.outlined);
  const total = usage?.split && usage.total_kcal != null ? `Tag gesamt ${formatWhole(usage.total_kcal)} kcal` : "";
  return {
    head: [h("section", { className: "analysis-chart-card", dataset: { energy: "" } }, energyGoalStrip(energyRead, energyPlanRow(energyRead)), ...energyGuardNotes(energyRead), offered ? learned : null)],
    more: [
      diaryFold("energyUsage", "Energieverbrauch", total, energyUsage(energyRead), offered ? null : learned),
      energyWeekCard(energyRead),
      energyDayStatusCard(energyRead),
    ].filter(Boolean),
  };
}

// "Welche Quelle trifft dein Gewicht?" (A2, athlete decision on #3397): one kcal/day scale for
// Verlauf's period; the own estimate as a mark with its green band, each source as a dot labelled
// with its value and signed distance, nearest first, under a verdict and one note line.
const FIT_SOURCE_NAMES = { katch_mcardle: "Katch-McArdle", cunningham: "Cunningham" };

const FIT_COLORS = { katch_mcardle: 1, cunningham: 2, device: 3 };

function energyFitSources(scale) {
  const own = scale.own_kcal;
  return scale.sources.filter((item) => item.total_kcal != null).map((item) => ({
    ...item,
    name: item.label || FIT_SOURCE_NAMES[item.source] || item.source,
    diff: own == null ? null : item.total_kcal - own,
  })).sort((a, b) => (a.diff == null ? a.total_kcal - b.total_kcal : Math.abs(a.diff) - Math.abs(b.diff)));
}

function energyFitSigned(diff) {
  // An equal value reads "0", so no "±" remains in the energy views (#3478).
  let sign = "";
  if (diff > 0) sign = "+";
  else if (diff < 0) sign = "−";
  return `${sign}${formatWhole(Math.abs(diff))}`;
}

// The weigh-ins' span the sources average over (#3613), else the period the own value covers.
function energyFitSpan(scale) {
  if (scale.span_start && scale.span_end) return `Vom ${deficitDay(scale.span_start)} bis ${deficitDay(scale.span_end)}`;
  const period = ANALYSIS_PERIODS.find((item) => item.days === scale.own_days);
  return `In ${period?.span ?? "den letzten " + scale.own_days + " Tagen"}`;
}

// The verdict names the own value and the server's one outlined source with its distance in this
// period (athlete decision, #3613); certain only by the 12-week rule (#3187).
function energyFitVerdict(read, scale, sources) {
  // The sentence stands only where nothing is drawn; beside a drawn scale it would contradict it (#3930).
  if (scale.own_kcal == null) return sources.length ? null : h("p", { className: "energy-fit-verdict" }, "Für einen Vergleich fehlen noch genug vollständig erfasste Tage und Wiegungen.");
  const parts = [`${energyFitSpan(scale)} verbrauchst du rund `, h("b", null, `${formatWhole(scale.own_kcal)} kcal am Tag`), "."];
  const named = sources.find((item) => item.source === read.outlined);
  if (named) {
    const more = named.diff >= 0 ? "mehr" : "weniger";
    parts.push(read.best === named.source
      ? [" Am besten trifft ", h("b", null, named.name), ` dein Gewicht, mit ${formatWhole(Math.abs(named.diff))} kcal ${more}.`]
      : [" Am besten bisher: ", h("b", null, named.name), ` (${energyFitSigned(named.diff)}) – noch nicht sicher.`]);
  }
  return h("p", { className: "energy-fit-verdict" }, ...parts.flat());
}

function energyFitDomain(scale, sources) {
  const values = sources.flatMap((item) => (item.learned_total_kcal == null ? [item.total_kcal] : [item.total_kcal, item.learned_total_kcal]));
  if (scale.own_kcal != null) values.push(scale.own_kcal - (scale.own_band_kcal || 0), scale.own_kcal + (scale.own_band_kcal || 0));
  const low = Math.floor(Math.min(...values) / 500) * 500;
  const high = Math.max(low + 500, Math.ceil(Math.max(...values) / 500) * 500);
  // The lane shares the row with the name and the value, so a tick every 1,000 keeps them apart.
  const step = (high - low) / 500 > 3 ? 1000 : 500;
  return { low, high, step, at: (value) => ((value - low) / (high - low)) * 100 };
}

// One positioned element of a lane; the position is set through the style object (CSP).
function energyFitMark(className, left, width = null, color = null) {
  const node = h("span", color ? { className, dataset: { color: String(color) } } : className);
  node.style.left = `${left.toFixed(1)}%`;
  if (width != null) node.style.width = `${width.toFixed(1)}%`;
  return node;
}

function energyFitLane(domain, scale, faint) {
  const lane = h("div", "energy-fit-lane");
  if (scale.own_kcal != null && scale.own_band_kcal != null) {
    const band = energyFitMark(`energy-fit-band${faint ? " is-faint" : ""}`, domain.at(scale.own_kcal - scale.own_band_kcal), domain.at(scale.own_kcal + scale.own_band_kcal) - domain.at(scale.own_kcal - scale.own_band_kcal));
    lane.append(band);
  }
  return lane;
}

function energyFitAxis(domain) {
  const axis = h("div", { className: "energy-fit-axis", "aria-hidden": "true" });
  for (let value = domain.low; value <= domain.high; value += domain.step) {
    const tick = energyFitMark("energy-fit-tick", domain.at(value));
    // The labels at the axis ends align to them when the lane takes the full width (#4869).
    if (value === domain.low) tick.dataset.edge = "start";
    else if (domain.at(value) > 99.9) tick.dataset.edge = "end";
    tick.textContent = formatWhole(value);
    axis.append(tick);
  }
  return axis;
}

function energyFitOwnRow(domain, scale) {
  const lane = energyFitLane(domain, scale, false);
  const value = h("span", "energy-fit-value", formatWhole(scale.own_kcal));
  if (scale.own_band_kcal != null) value.append(energyKcalSpan(scale.own_kcal, scale.own_band_kcal));
  lane.append(energyFitMark("energy-fit-own", domain.at(scale.own_kcal)));
  return h("li", { className: "energy-fit-row", dataset: { fitSource: "own" } }, h("span", "energy-fit-name", "Deine Daten"), lane, value);
}

function energyFitLabel(scale, total) {
  return scale.own_kcal == null ? formatWhole(total) : `${formatWhole(total)} (${energyFitSigned(total - scale.own_kcal)})`;
}

// A source row: its name left, one lane with its dot, "value (signed distance)" right; inside marks
// a distance within the own band. A formula row with a learned everyday adds a ring at its total
// with it, linked to the dot, and "mit Alltag ≈ …" under its value (#3723).
function energyFitSourceRow(domain, scale, item) {
  const color = FIT_COLORS[item.source];
  const lane = energyFitLane(domain, scale, true);
  const value = h("span", "energy-fit-value", energyFitLabel(scale, item.total_kcal));
  const learned = item.learned_total_kcal;
  // A term of 0 would put the ring over the dot, so only the line names it (review, #3723).
  const ring = learned != null && learned !== item.total_kcal;
  if (learned != null) value.append(h("span", { className: "energy-span", dataset: { fitLearned: "" } }, `mit Alltag ≈ ${energyFitLabel(scale, learned)}`));
  if (ring) {
    const [from, to] = [domain.at(item.total_kcal), domain.at(learned)];
    lane.append(energyFitMark("energy-fit-link", Math.min(from, to), Math.abs(to - from), color));
  }
  lane.append(energyFitMark("energy-fit-point", domain.at(item.total_kcal), null, color));
  if (ring) lane.append(energyFitMark("energy-fit-learned", domain.at(learned), null, color));
  const inside = item.diff != null && scale.own_band_kcal != null && Math.abs(item.diff) <= scale.own_band_kcal;
  return h("li", { className: "energy-fit-row", dataset: { fitSource: item.source, inside: String(inside) } }, h("span", { className: "energy-fit-name", dataset: { color: String(color) } }, item.name), lane, value);
}

// The legend under the rows once a ring is shown; the note under the card says "vorläufig" until every shown term qualifies.
function energyFitLegend(sources) {
  const learned = sources.filter((item) => item.learned_total_kcal != null);
  if (!learned.length) return null;
  return h("div", { className: "energy-fit-legend", dataset: { energyFitLegend: "" } },
    h("span", null, h("i", "is-full"), "Formel allein"), h("span", null, h("i", "is-ring"), "mit Alltag"));
}

function energyFitNoteText(scale, key, provisional = false) {
  // The green band belongs to the own value: without one it is not drawn and not explained (#3930).
  const band = scale.own_kcal == null ? "" : " Grünes Band: so genau kennt die App deinen echten Verbrauch – liegt eine Quelle darin, trifft sie.";
  const ring = provisional ? " „Mit Alltag“ ist vorläufig, bis jeder Wert die Prüfung besteht." : "";
  return `kcal pro Tag, Ø ${verlaufPeriod(key).label}.${band}${ring} ${scale.weeks_with_data} von ${scale.weeks} Wochen mit Daten.`;
}

function energyFitScale(read, key) {
  const scale = read?.fit_scale?.[key];
  const card = h("section", { className: "analysis-chart-card energy-fit", dataset: { energyFit: key } }, verlaufHead("Welche Quelle trifft dein Gewicht?", verlaufPeriod(key).label));
  if (!scale) return card;
  const sources = energyFitSources(scale);
  const verdict = energyFitVerdict(read, scale, sources);
  if (verdict) card.append(verdict);
  if (sources.length || scale.own_kcal != null) {
    const domain = energyFitDomain(scale, sources);
    const rows = sources.map((item) => energyFitSourceRow(domain, scale, item));
    if (scale.own_kcal != null) rows.unshift(energyFitOwnRow(domain, scale));
    card.append(energyFitAxis(domain), h("ul", "energy-fit-rows", rows), ...[energyFitLegend(sources)].filter(Boolean));
  }
  card.append(h("p", { className: "analysis-reference-note", dataset: { energyFitNote: "" } }, energyFitNoteText(scale, key, sources.some((item) => item.learned_total_kcal != null && !item.learned_qualified))));
  return card;
}
