let nutritionLoadSequence = 0;
let nutritionHistoryPeriod = "28d";

function restoreNutritionPeriod() {
  nutritionHistoryPeriod = storedAnalysisPeriod("nutrition", nutritionHistoryPeriod);
}

function renderNutritionSegments(route) {
  const week = route === "nutrition/week";
  const fuelling = route === "nutrition/fuelling";
  const products = route === "nutrition/products";
  const body = route === "nutrition/body";
  // A failed skinfold read is read again on the next visit of Körper (#4455).
  if (body) forgetFailedSkinfolds();
  const names = { "nutrition/diary": "Tagebuch", "nutrition/fuelling": "Verpflegung", "nutrition/week": "Verlauf", "nutrition/body": "Körper", "nutrition/products": "Produkte" };
  document.querySelector("#nutritionRefreshButton").setAttribute("aria-label", `Ernährung aktualisieren: ${names[route] || "Tagebuch"}`);
  document.querySelector("#nutritionDiary").hidden = week || fuelling || products || body;
  document.querySelector("#nutritionFuelling").hidden = !fuelling;
  document.querySelector("#bodyAnalysisCharts").hidden = !body;
  document.querySelector("#nutritionStatus").hidden = week || fuelling || products || body;
  document.querySelector("#nutritionWeek").hidden = !week;
  document.querySelector("#nutritionProductsPanel").hidden = !products;
  document.querySelectorAll("[data-nutrition-segment]").forEach((link) => {
    const activeSegment = Object.keys(names).includes(route) ? route.split("/")[1] : "diary";
    const active = link.dataset.nutritionSegment === activeSegment;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
}

function nutritionNumber(value, unit = "") {
  if (value == null || value === "") return "–";
  const number = Number(value);
  return Number.isFinite(number) ? AppFormat.number(number, { digits: 1, minDigits: unit === "g" ? 1 : 0 }) : String(value);
}

// A diary write reports its text with "Rückgängig" while the change can still be undone.
// `change` is one undo reference, or a list of them (a relog of several meals, #4915) taken back together.
function showNutritionReceipt(status, message, change, afterUndo) {
  const text = h("span", null, `${message} `);
  status.replaceChildren(text);
  const changes = (Array.isArray(change) ? change : [change]).filter((item) => item?.id);
  if (!changes.length) return;
  const undo = h("button", { type: "button", className: "message-undo" }, "Rückgängig");
  undo.addEventListener("click", async () => {
    setSaving(undo, true);
    try {
      const [first] = changes;
      await (changes.length === 1
        ? api("/api/change-history/undo", { method: "POST", body: JSON.stringify({ change_id: first.id, expected_current_hash: first.after_hash }) })
        : api("/api/change-history/undo-batch", { method: "POST", body: JSON.stringify({ changes: changes.map((item) => ({ id: item.id, after_hash: item.after_hash })) }) }));
      await afterUndo?.();
      status.textContent = "Zurückgenommen.";
    } catch (error) {
      setSaving(undo, false);
      text.textContent = `${error.message} `;
    }
  });
  status.append(undo);
}

async function deleteNutritionEntry(item) {
  // Acts at once (athlete decision, #3934 G-03): "Rückgängig" in the receipt takes the question's place.
  const status = document.querySelector("#nutritionStatus");
  try {
    const result = await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id: item.id }) });
    await loadNutrition({ preserve: true });
    showNutritionReceipt(status, "Mahlzeit gelöscht.", result.change, () => loadNutrition({ preserve: true }));
    return true;
  } catch (error) { status.textContent = `Mahlzeit konnte nicht gelöscht werden: ${error.message}`; return false; }
}

// Flags or clears a meal as estimated; the logged values stay, the energy table reads again (#3100).
async function markNutritionEstimate(item) {
  const status = document.querySelector("#nutritionStatus");
  const flag = !item.estimate_uncertain;
  const reload = () => { resetEnergy(); return loadNutrition({ preserve: true }); };
  try {
    const result = await api("/api/nutrition/entry/estimate", { method: "POST", body: JSON.stringify({ id: item.id, estimate_uncertain: flag }) });
    await reload();
    showNutritionReceipt(status, flag ? "Als geschätzt markiert." : "Markierung entfernt.", result.change, reload);
  } catch (error) { status.textContent = `Markierung konnte nicht gespeichert werden: ${error.message}`; }
}

// Marks the shown day for the energy model, or clears the mark (#4922); the energy read and the diary read again.
const DIARY_DAY_MARK_RECEIPTS = { complete: "Als vollständig markiert.", exclude: "Als nicht gewertet markiert." };

async function saveDiaryDayMark(day, mark, button) {
  const status = document.querySelector("#nutritionStatus");
  const reload = () => { resetEnergy(); return loadNutrition({ preserve: true }); };
  setSaving(button, true);
  try {
    const result = await api("/api/nutrition/day-mark", { method: "PUT", body: JSON.stringify({ date: day, mark }) });
    await reload();
    showNutritionReceipt(status, DIARY_DAY_MARK_RECEIPTS[mark] || "Wertung automatisch.", result.change, reload);
  } catch (error) {
    setSaving(button, false);
    status.textContent = `Wertung konnte nicht gespeichert werden: ${error.message}`;
  }
}

// "Open Food Facts" or "Yazio" for a product from a database; "" for an own product.
function nutritionDatabaseLabel(product) {
  if (!product?.origin || product.origin === "own") return "";
  return { open_food_facts: "Open Food Facts", yazio: "Yazio" }[product.origin] || "Datenbank";
}

// Who logged a meal; an estimated component names the same source (#3297).
const NUTRITION_SOURCE_LABELS = { coach: "Coach", photo: "Foto", voice: "Sprache", manual: "Manuelle Angabe" };

function nutritionComponentSource(basis, sourceLabel = "Erfasst") {
  const kind = basis?.kind;
  if (kind === "local_product" || kind === "product") {
    const product = basis.product || basis;
    const database = nutritionDatabaseLabel(product);
    const source = product.source === "packaging_label" ? "Verpackungsangabe" : product.source;
    const label = product.product_name || product.name || (database ? "Datenbankprodukt" : "Gespeichertes Produkt");
    if (database) return `Datenbankprodukt: ${label} · ${database}`;
    return ["Gespeichertes Produkt: " + label, source].filter(Boolean).join(" · ");
  }
  if (kind === "database") {
    const food = basis.food || basis;
    return [food.source || "Datenbank", food.name].filter(Boolean).join(": ");
  }
  if (kind === "packaging_label") return "Verpackungsangabe";
  if (kind === "manual") return "Manuelle Angabe";
  if (kind === "estimate") return sourceLabel;
  return "Quelle unbekannt";
}

// "1890 kcal" keeps its text; the unit is set smaller than the value (#1789).
function setValueWithUnit(element, text) {
  const split = text.lastIndexOf(" ");
  if (split < 1) { element.textContent = text; return element; }
  element.replaceChildren(text.slice(0, split), " ", h("span", "nutrition-unit", text.slice(split + 1)));
  return element;
}

// The full citation of the BLS stays in the stored basis; the card names it short (#4037).
function nutritionFoodSource(source) {
  return /Bundeslebensmittelschlüssel \(BLS\)/.test(source) ? "BLS" : source;
}

function nutritionBasisLabel(basis, sourceLabel) {
  if (basis?.kind === "composite") return "";
  if (basis?.kind === "database") {
    return "Datenbankberechnung · " + basis.ingredients.map((food) => `${nutritionFoodSource(food.source)}: ${food.name}, ${food.amount} ${food.unit} (Basis 100 ${food.basis_unit})`).join("; ");
  }
  if (basis?.kind === "product" || basis?.kind === "local_product") {
    const product = basis.product || basis;
    const name = product.product_name || product.name || "Produkt";
    const database = nutritionDatabaseLabel(product);
    const source = database || product.source ? ` (${database || product.source})` : "";
    const amount = basis.amount != null ? ` · ${basis.amount} ${basis.unit || "g"}` : "";
    return `${database ? "Datenbankprodukt" : "Lokales Produkt"} · ${name}${source}${amount}`;
  }
  if (basis?.kind === "manual_correction") return "Manuell korrigierte Nährwerte";
  if (basis?.kind === "packaging_label") return "Verpackungsangabe";
  return sourceLabel;
}

function nutritionComponentDetails(item) {
  const components = item.nutrition_basis?.kind === "composite" ? item.nutrition_basis.components : [];
  if (!Array.isArray(components) || !components.length) return null;
  return h("details", "nutrition-components",
    h("summary", null, `Zutaten anzeigen (${components.length})`),
    h("ul", "nutrition-component-list", components.map((component) => h("li", null,
      h("strong", null, component.name || "Unbenannte Zutat"),
      h("span", null, ` · ${component.amount ?? "–"} ${component.unit || ""}`.trim()),
      h("span", null, ` · ${nutritionNumber(component.kcal)} kcal · Kohlenhydrate ${nutritionNumber(component.carbs_g, "g")} g · Protein ${nutritionNumber(component.protein_g, "g")} g · Fett ${nutritionNumber(component.fat_g, "g")} g`),
      h("small", null, nutritionComponentSource(component.nutrition_basis, NUTRITION_SOURCE_LABELS[item.source]))))));
}

const NUTRITION_MEAL_LABELS = { breakfast: "Frühstück", lunch: "Mittagessen", dinner: "Abendessen", snack: "Snack" };
// Types meals stored before #4866 keep: shown and kept on an edit, never offered for a new entry.
const NUTRITION_STORED_MEAL_LABELS = { ...NUTRITION_MEAL_LABELS, pre_session: "Vor der Einheit", during_session: "Während der Einheit" };

function nutritionMealTitle(item) {
  const mealLabel = NUTRITION_STORED_MEAL_LABELS[item.meal_type] || "Mahlzeit";
  const mealTime = item.logged_time_known === false ? "" : String(item.logged_at).split("T")[1]?.slice(0, 5) || "";
  return mealTime ? `${mealTime} · ${mealLabel}` : mealLabel;
}

const NUTRITION_SPORTS = { run: "Lauf", ride: "Rad", swim: "Schwimmen", walk: "Gehen", hike: "Wandern", strength: "Kraft", row: "Rudern", nordic_ski: "Langlauf", alpine_ski: "Ski alpin", yoga: "Yoga" };

// "2:31 h" for a number of seconds, "" for an unknown one.
function nutritionHourMinute(seconds) {
  const minutes = Math.round(Number(seconds) / 60);
  return Number.isFinite(minutes) && minutes > 0 ? `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")} h` : "";
}

// "Lauf · 09:12 · 2:31 h"
function nutritionSessionLabel(session) {
  return [NUTRITION_SPORTS[session.sport] || "Einheit", String(session.started_at_local || "").slice(11, 16), nutritionHourMinute(session.elapsed_duration_s)].filter(Boolean).join(" · ");
}

// Links a session-slot entry to a Garmin activity of the day, or to none (#4912).
async function chooseNutritionSession(item, sessionId) {
  const status = document.querySelector("#nutritionStatus");
  const reload = () => loadNutrition({ preserve: true });
  try {
    const result = await api("/api/nutrition/entry/session", { method: "POST", body: JSON.stringify({ id: item.id, session_id: sessionId }) });
    await reload();
    showNutritionReceipt(status, sessionId ? "Einheit zugeordnet." : "Einheit entfernt.", result.change, reload);
  } catch (error) { status.textContent = `Einheit konnte nicht gespeichert werden: ${error.message}`; }
}

// The session of a "Vor/Während der Einheit" entry: the time rule's or the chosen one, and the day's activities to choose from.
function nutritionSessionBlock(item, sessions) {
  if (item.session === undefined) return [];
  const { session } = item;
  const automatic = session?.automatic ? " (automatisch)" : "";
  const info = h("p", "tab-sync-detail", session ? `Einheit: ${nutritionSessionLabel(session)}${automatic}` : "Einheit: keine");
  const choices = sessions.map((found) => [nutritionSessionLabel(found), found.id]);
  // "Keine" stays out when the entry already has none by choice.
  if (session || !item.session_chosen) choices.push(["Keine", null]);
  const actions = h("div", "nutrition-actions");
  const showChoices = () => {
    actions.replaceChildren(...choices.map(([label, id]) => {
      const choice = h("button", { type: "button", className: "secondary-button" }, label);
      choice.addEventListener("click", async () => {
        setSaving(choice, true);
        try { await chooseNutritionSession(item, id); } finally { setSaving(choice, false); }
      });
      return choice;
    }));
    // The pressed button is gone: keep the focus in the choices.
    actions.firstElementChild?.focus();
  };
  if (session) {
    const change = h("button", { type: "button", className: "secondary-button" }, "Einheit ändern");
    change.addEventListener("click", showChoices);
    actions.append(change);
  } else if (sessions.length) showChoices();
  return [info, actions.childElementCount ? actions : null];
}

function nutritionCard(item, template, sessions = []) {
  const sourceLabel = NUTRITION_SOURCE_LABELS[item.source] || "Erfasst";
  const basisLabel = nutritionBasisLabel(item.nutrition_basis, sourceLabel);
  // The default (typed in by hand) is not repeated under every meal; any other source is shown.
  const isDefaultSource = !template && item.source === "manual" && basisLabel === sourceLabel;
  const sourceText = basisLabel && !isDefaultSource ? basisLabel : "";
  const volume = item.volume_ml > 0 ? ` · ${AppFormat.number(item.volume_ml, { digits: 0 })} ml` : "";
  const title = h("h3", null, template ? item.name : nutritionMealTitle(item), ...(template ? [] : nutritionEstimateChip(item)));
  const card = h("article", "nutrition-card",
    template ? title : h("div", "nutrition-card-head", title, nutritionEditButton(item), nutritionDeleteButton(item)),
    h("p", null, item.description),
    h("p", "nutrition-macros", `${nutritionNumber(item.kcal)} kcal · Kohlenhydrate ${nutritionNumber(item.carbs_g, "g")} g · Protein ${nutritionNumber(item.protein_g, "g")} g · Fett ${nutritionNumber(item.fat_g, "g")} g${template ? " / Portion" : ""}${volume}`),
    template ? null : nutritionSessionBlock(item, sessions),
    sourceText ? h("small", null, sourceText) : null);
  // The meal's ingredients; its estimate mark and "Als Mahlzeit speichern" are in "Mahlzeit bearbeiten" (#4305).
  const details = template ? null : nutritionComponentDetails(item);
  if (details) card.append(details);
  return card;
}

// The pencil in a meal card's head opens its components (#3948).
function nutritionEditButton(item) {
  const button = messageActionButton("edit", `Mahlzeit bearbeiten: ${item.description}`);
  button.addEventListener("click", () => void openNutritionMealEdit(item));
  return button;
}

// A meal whose amounts were estimated (restaurant, friends) says so in its title (#3100).
function nutritionEstimateChip(item) {
  if (!item.estimate_uncertain) return [];
  const chip = createStatusChip("Menge geschätzt", "estimate");
  chip.classList.add("estimate-chip");
  return [" ", chip];
}

// The trash icon in a meal card's head deletes the meal at once, with the receipt's undo.
function nutritionDeleteButton(item) {
  const remove = messageActionButton("trash", `Mahlzeit löschen: ${item.description}`);
  remove.addEventListener("click", async () => {
    // One tap, one delete: the button waits for the request, as the removed dialog did.
    setSaving(remove, true);
    try { await deleteNutritionEntry(item); } finally { setSaving(remove, false); }
  });
  return remove;
}

function nutritionExpenditureDate(value) {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return "Datum unbekannt";
  const parsed = new Date(`${value}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return "Datum unbekannt";
  return new Intl.DateTimeFormat("de-DE", { day: "2-digit", month: "2-digit", year: "numeric", timeZone: "UTC" }).format(parsed);
}

function appendNutritionTotals(totals, day) {
  // Empty days report zero totals, which are unknown, so the tiles stay "nicht erfasst".
  const hasEntries = Number(day.entry_count) > 0;
  for (const [label, key, unit] of [["Kalorien", "kcal", "kcal"], ["Kohlenhydrate", "carbs_g", "g"], ["Protein", "protein_g", "g"], ["Fett", "fat_g", "g"]]) {
    const tile = nutritionTotalTile(label, key, unit, day, hasEntries);
    if (key === "kcal") tile.classList.add("is-hero");
    totals.append(tile);
  }
  totals.append(nutritionMinorLine(day, hasEntries));
}

// Zucker, Ballaststoffe, Salz and Gesättigte Fettsäuren as one slim line (#4300, #5045); each value keeps its own "nicht erfasst",
// and "nur erfasste Einträge" stands once on the right when any value is only a partial sum.
function nutritionMinorLine(day, hasEntries) {
  const line = h("div", "nutrition-minor-line");
  let partial = false;
  for (const [index, [label, key]] of [["Zucker", "sugar_g"], ["Ballaststoffe", "fiber_g"], ["Salz", "salt_g"], ["Gesättigte Fettsäuren", "saturated_fat_g"]].entries()) {
    const read = nutritionTotalValue(key, "g", day, hasEntries);
    partial ||= read.partial;
    line.append(h("span", null, `${index ? " · " : ""}${label} `, read.value));
  }
  if (partial) line.append(h("span", "nutrition-minor-partial", "nur erfasste Einträge"));
  return line;
}

// A day total with its value element: the complete sum, else a known partial sum, else "nicht erfasst".
function nutritionTotalValue(key, unit, day, hasEntries) {
  const value = h("strong");
  const complete = hasEntries ? day[`total_${key}`] : null;
  const total = hasEntries ? (complete ?? day.known_macro_totals?.[key] ?? day.known_intake_totals?.[key]) : null;
  if (total == null) markValueMissing(value);
  else setValueWithUnit(value, `${nutritionNumber(total, unit)} ${unit}`);
  return { value, complete, partial: complete == null && total != null };
}

function nutritionTotalTile(label, key, unit, day, hasEntries) {
  const tile = h("div", "nutrition-total");
  const { value, complete, partial } = nutritionTotalValue(key, unit, day, hasEntries);
  const range = day.macro_ranges?.[key];
  if (complete != null && Array.isArray(range) && range.length === 2) {
    if (complete < range[0] && day.date < todayIso()) tile.classList.add("nutrition-below-range");
    else if (complete > range[1]) tile.classList.add("nutrition-above-range");
  }
  // A partial sum of known values is shown only with a label that says what it holds.
  tile.append(value, h("span", null, label + (partial ? " · nur erfasste Mahlzeiten" : "")));
  return tile;
}

function appendNutritionMacroNote(totals, entriesWithoutMacros) {
  if (entriesWithoutMacros > 0) {
    totals.append(h("p", "nutrition-total-note", entriesWithoutMacros === 1 ? "1 Eintrag ohne vollständige Makros" : `${entriesWithoutMacros} Einträge ohne vollständige Makros`));
  }
}

function nutritionWeekValue(value, unit, signed = false) {
  if (value == null) return "Nicht verfügbar";
  const prefix = signed && value > 0 ? "+" : "";
  const suffix = unit ? ` ${unit}` : "";
  return `${prefix}${AppFormat.number(value, { digits: unit === "g" ? 1 : 0 })}${suffix}`;
}

function renderNutritionHistoryPeriod() {
  const root = document.querySelector("#nutritionHistoryPeriod");
  if (!root.childElementCount) {
    root.append(analysisPeriodControls("Zeitraum für Ernährung", nutritionHistoryPeriod, (period) => {
      nutritionHistoryPeriod = period;
      void loadNutrition();
    }, { remember: "nutrition" }));
  }
  root.querySelectorAll("button").forEach((button, index) => {
    button.setAttribute("aria-pressed", String(ANALYSIS_PERIODS[index].key === nutritionHistoryPeriod));
  });
  document.querySelector("#nutritionRefreshButton").setAttribute("aria-label", `Ernährung aktualisieren: Verlauf, ${verlaufPeriod().label}`);
}

// The Monday of a date: a week of the Verlauf is a calendar week, as in Körper (#3930).
function nutritionWeekStart(date) {
  const day = new Date(`${date}T12:00:00Z`);
  return new Date(day.getTime() - ((day.getUTCDay() + 6) % 7) * 86400000).toISOString().slice(0, 10);
}

// Up to 4 weeks show a row per day; 3, 6 and 12 months a row per calendar week, so the list stays short (#3704).
function nutritionChartDays(days) {
  if (days.length <= 28) return days;
  const weeks = [];
  for (const day of days) {
    const start = nutritionWeekStart(day.date);
    if (weeks.at(-1)?.start === start) weeks.at(-1).days.push(day);
    else weeks.push({ start, days: [day] });
  }
  return weeks.map(({ start, days: week }) => {
    const point = { date: week[0].date, end_date: week.at(-1).date, week_start: start, week_days: week.length };
    for (const key of ["intake_kcal", "expenditure_kcal", "balance_kcal"]) {
      const values = week.map((day) => day[key]).filter(Number.isFinite);
      point[`${key}_days`] = values.length;
      point[key] = values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
    }
    return point;
  });
}

// A day label of the Verlauf: day and month, with the year once the period is longer than three months (#3930).
function nutritionDayLabel(value) {
  const full = nutritionExpenditureDate(value);
  return nutritionWeekShown?.days.length > 91 ? full : full.slice(0, 5);
}

// The period of the Verlauf: the start keeps its year when it is not the end's year.
function nutritionPeriodText(startDate, endDate) {
  const start = nutritionExpenditureDate(startDate);
  return `${startDate?.slice(0, 4) === endDate?.slice(0, 4) ? start.slice(0, 6) : start}–${nutritionExpenditureDate(endDate)}`;
}

// Days without intake and expenditure are shown as one row per run (#1789).
function nutritionChartRows(chartDays) {
  const rows = [];
  for (const day of chartDays) {
    if (Number.isFinite(day.intake_kcal) || Number.isFinite(day.expenditure_kcal)) { rows.push({ day }); continue; }
    const last = rows.at(-1);
    if (last?.empty) last.end = day.end_date || day.date;
    else rows.push({ empty: true, start: day.date, end: day.end_date || day.date });
  }
  return rows;
}

// "22.11.–13.11." for a run of days, one date for a run of one.
function nutritionRunLabel({ start, end }) {
  const first = nutritionDayLabel(start);
  const last = nutritionDayLabel(end);
  return first === last ? first : `${first}–${last}`;
}

function nutritionEmptyRunRow(run) {
  return h("div", "nutrition-week-chart-day is-empty", h("strong", null, nutritionRunLabel(run)), h("span", null, "keine Daten"));
}

// One bar of a row: Aufnahme blue, Verbrauch green, with its amount.
function nutritionChartSeries(day, [key, label, kind], scale) {
  const value = day[key];
  const track = h("span", "nutrition-week-chart-track");
  if (Number.isFinite(value) && value >= 0) {
    const bar = h("span", "nutrition-week-chart-bar");
    bar.style.width = `${value / scale * 100}%`;
    track.append(bar);
  } else track.classList.add("is-missing");
  const amountText = value == null ? "–" : nutritionWeekValue(value, "kcal");
  const coverage = day.end_date ? `${day[key + "_days"]} von ${day.week_days} Tagen` : "";
  let ariaLabel = `${label}: ${amountText}${value == null ? " (keine Daten)" : ""}`;
  if (coverage) ariaLabel = `${label}: ${amountText}, ${coverage}`;
  return h("div", { className: `nutrition-week-chart-series is-${kind}`, "aria-label": ariaLabel },
    track, h("span", null, amountText, coverage ? [h("br"), h("small", null, coverage)] : null));
}

// The day's balance, coloured by its distance to the energy goal (#3704); a day of today's week
// is compared with its own deficit (#4580).
function nutritionChartBalance(balance, goal, date = null) {
  const distance = verlaufGoalDistance(balance, goal, date);
  const text = balance == null ? "keine Daten" : nutritionWeekValue(balance, "kcal", true);
  return h("span", { className: "nutrition-week-chart-balance", "aria-label": `Bilanz: ${text}`, dataset: distance ? { goalDistance: distance } : {} },
    balance == null ? "–" : nutritionWeekValue(balance, "", true));
}

// "Woche ab 16.11." for a week row, "Diese Woche" for the one that holds today, else the day.
function nutritionRowLabel(day) {
  if (!day.end_date) return nutritionDayLabel(day.date);
  // The Verlauf ends yesterday, so the week of today is told by its Monday, not by the last day it holds.
  if (day.week_start === nutritionWeekStart(todayIso())) return "Diese Woche";
  const start = nutritionDayLabel(day.week_start);
  return "Woche ab " + (start.length === 5 ? start + "." : start);
}

// The names of a row's three columns, drawn once above the rows.
function nutritionChartHead(weekly) {
  return h("div", "nutrition-week-chart-head", h("strong", null, weekly ? "Woche" : "Tag"), h("span", null, "Aufnahme · Verbrauch"), h("span", null, "Bilanz"));
}

// A logged day the energy model does not count carries a chip, a day the athlete marked says so (#4922);
// a day without entries is plain.
function nutritionDayChip(day) {
  const status = day.day_status;
  if (day.end_date || !status) return null;
  if (status.reason === "marked_complete") return [h("br"), h("span", "status-chip success", "markiert")];
  if (status.reason === "marked_exclude") return [h("br"), h("span", "status-chip warning", "nicht gewertet")];
  if (status.counted || status.reason === "no_entries") return null;
  return [h("br"), h("span", "status-chip warning", "zählt nicht")];
}

// A row of the Tagesverlauf: the day, its two bars and, right, its balance.
function nutritionChartDayRow(day, scale, goal = null) {
  const bars = h("div", "nutrition-week-chart-bars",
    ...[["intake_kcal", "Aufnahme", "intake"], ["expenditure_kcal", "Verbrauch", "expenditure"]].map((series) => nutritionChartSeries(day, series, scale)));
  return h("div", "nutrition-week-chart-day",
    h("strong", { "aria-label": (day.end_date && `${nutritionExpenditureDate(day.date)} bis ${nutritionExpenditureDate(day.end_date)}`) || null }, nutritionRowLabel(day), nutritionDayChip(day)),
    bars, nutritionChartBalance(day.balance_kcal, goal, day.end_date ? null : day.date));
}

// One likely logging mistake of the period (#4922) as its sentence.
function nutritionAnomalyText(item) {
  const name = String(item.name || "").split(" · ")[0];
  const amount = (value) => `${formatWhole(value)} ${item.unit}`;
  if (item.kind === "missing_slot") return `Kein ${NUTRITION_MEAL_LABELS[item.meal_type] || "Mahl"} (sonst an ${item.usual_days} von ${item.logged_days} Tagen)`;
  if (item.kind === "amount_high") return `${name} ${amount(item.amount)}, sonst ${amount(item.usual_amount)}`;
  if (item.kind === "duplicate") return `${name} zweimal um ${item.times.join(" und ")}`;
  if (item.kind === "no_macros") return `${name} ohne Makros`;
  return `${item.share_pct} % der kcal geschätzt`;
}

// "Auffälligkeiten": the period's list, newest first; no card without one.
function renderNutritionAudit(week) {
  const items = week.anomalies || [];
  document.querySelector("#nutritionWeekAudit").replaceChildren(...(items.length ? [h("section", "analysis-chart-card",
    verlaufHead("Auffälligkeiten", verlaufPeriod().label),
    ...items.map((item) => h("div", "nutrition-audit-row", h("strong", null, nutritionDayLabel(item.date)), h("span", null, nutritionAnomalyText(item)))))] : []));
}

const NUTRITION_WEEK_MACROS = [["Kohlenhydrate", "carbs_g"], ["Protein", "protein_g"], ["Fett", "fat_g"], ["Zucker", "sugar_g"], ["Ballaststoffe", "fiber_g"], ["Salz", "salt_g"]];

// One stat tile of Verlauf's cards: label, value, a small line; a missing value says so.
function nutritionStatTile(label, value, unit, note, signed = false) {
  const number = h("strong");
  if (value == null) markValueMissing(number); else setValueWithUnit(number, nutritionWeekValue(value, unit, signed));
  return h("div", "stat-tile", h("span", null, label), number, note ? h("small", null, note) : null);
}

// "Makros" as tiles; Zucker, Ballaststoffe and Salz only when logged on any day of the period (#3704).
function nutritionMacroCard(week) {
  const tiles = NUTRITION_WEEK_MACROS
    .filter(([, key]) => !["sugar_g", "fiber_g", "salt_g"].includes(key) || week.averages[key]?.days > 0)
    .map(([label, key]) => nutritionStatTile(label, week.averages[key].value, "g", `an ${week.averages[key].days} von ${week.days.length} Tagen`));
  return h("section", { className: "analysis-chart-card", dataset: { verlaufCard: "macros" } }, verlaufHead("Makros", `${verlaufPeriod().label} · Ø pro Tag`), h("div", "stat-tiles", tiles));
}

// The goal as a balance per day: "Ziel −300" for a deficit, "Ziel +300" for a surplus, "Ziel 0" to hold.
// A period shows its own aim (`aim_kcal`, from its fit scale, #4580), else the set goal.
function nutritionGoalText(goal) {
  if (!goal) return null;
  if (goal.goal === "hold") return "Ziel 0";
  return `Ziel ${goal.goal === "build" ? "+" : "−"}${formatWhole(goal.aim_kcal ?? goal.goal_kcal)}`;
}

// "Bilanz": the mean balance per day as the hero, coloured by its distance to the goal (#3606),
// with the goal beside it, then Aufnahme, Verbrauch and Summe; the title row names the dates and the
// days with a balance (#3704).
function nutritionBalanceCard(week, goal) {
  const dayCount = week.days.length;
  const balance = week.balance_kcal;
  const average = week.balance_days > 0 && balance != null ? Math.sign(balance) * Math.round(Math.abs(balance / week.balance_days)) || 0 : null;
  const distance = verlaufGoalDistance(average, goal);
  const number = h("strong");
  if (average == null) markValueMissing(number); else setValueWithUnit(number, nutritionWeekValue(average, "kcal", true));
  const aim = nutritionGoalText(goal);
  const hero = h("p", { className: "verlauf-hero", dataset: distance ? { goalDistance: distance } : {} }, number, h("small", null, "Ø pro Tag"), aim ? h("small", "verlauf-goal", aim) : null);
  const period = `${nutritionPeriodText(week.start_date, week.end_date)} · Bilanz an ${week.balance_days} von ${dayCount} Tagen`;
  // The period balance's expenditure is the own day total (athlete decision, #3600).
  const tiles = [nutritionStatTile("Aufnahme", week.averages.intake_kcal.value, "kcal", `Ø pro Tag · an ${week.averages.intake_kcal.days} Tagen`),
    nutritionStatTile("Verbrauch", week.averages.expenditure_kcal.value, "kcal", week.expenditure_source === "own" ? "Ø pro Tag · aus deinen Daten" : "Ø pro Tag"),
    nutritionStatTile("Summe", balance, "kcal", null, true)];
  return h("section", { className: "analysis-chart-card", dataset: { verlaufCard: "balance" } }, verlaufHead("Bilanz", period), hero, h("div", "stat-tiles is-three", tiles));
}

// "Verpflegung lange Einheiten" (#4912): each long session's carbohydrates per hour on a 0 to 120 g/h track, the
// advised band dashed. A value the position stand does not establish says so; an unknown one is "–".
const NUTRITION_FUELLING_PATH = "/api/nutrition/session-fuelling";
const NUTRITION_FUELLING_SCALE_G = 120;

function nutritionFuellingTrack(perHour, advised, scale = NUTRITION_FUELLING_SCALE_G) {
  const share = (grams) => `${Math.min(Math.max(grams, 0), scale) / scale * 100}%`;
  const track = h("span", "nutrition-fuelling-track");
  if (perHour != null) {
    const bar = h("span", "nutrition-week-chart-bar");
    bar.style.width = share(perHour);
    track.append(bar);
  }
  if (advised?.low_g != null && advised.high_g > advised.low_g) {
    const band = h("span", "nutrition-fuelling-band");
    band.style.left = share(advised.low_g);
    band.style.width = share(advised.high_g - advised.low_g);
    track.append(band);
  }
  return track;
}

// "06.12 · Lauf 2:31 h"
function nutritionFuellingTitle(session) {
  const start = String(session.started_at_local);
  return [`${start.slice(8, 10)}.${start.slice(5, 7)}`, `${NUTRITION_SPORTS[session.sport] || "Einheit"} ${nutritionHourMinute(session.duration_s)}`.trim()].join(" · ");
}

function nutritionFuellingRow(session) {
  const { advised, during, before } = session;
  const perHour = during.carbs_g_per_h;
  const unit = (value, text) => (value == null ? "–" : `${AppFormat.number(value, { digits: 0 })} ${text}`);
  const unsure = perHour != null && advised?.established_max_g != null && perHour > advised.established_max_g;
  const title = nutritionFuellingTitle(session);
  const sweat = during.sweat_loss_ml_per_h == null ? "" : ` (Garmin-Schweiß ${AppFormat.number(during.sweat_loss_ml_per_h, { digits: 0 })})`;
  const drunk = during.entries ? `Getrunken ${unit(during.ml_per_h, "ml/h")}${sweat} · Natrium ${unit(during.sodium_mg_per_h, "mg/h")}` : "Nichts während der Einheit eingetragen";
  const lead = before.minutes_before == null ? "" : `, ${nutritionHourMinute(before.minutes_before * 60)} vor Start`;
  const earlier = before.carbs_g_per_kg == null ? "Vorher –" : `Vorher ${AppFormat.number(before.carbs_g_per_kg, { digits: 1 })} g/kg${lead}`;
  return h("div", "nutrition-fuelling-row",
    h("div", "nutrition-fuelling-top", h("strong", null, title), h("strong", null, `${unit(perHour, "g/h")}${unsure ? " · noch nicht gesichert" : ""}`)),
    nutritionFuellingTrack(perHour, advised),
    h("span", "nutrition-fuelling-detail", drunk, during.entries || before.entries ? [h("br"), earlier] : null),
    nutritionToleranceLine(session));
}

function renderNutritionFuelling(read) {
  const sessions = read.sessions || [];
  document.querySelector("#nutritionFuellingCards").replaceChildren(...(sessions.length
    ? [h("section", { className: "analysis-chart-card", dataset: { verlaufCard: "fuelling" } },
      verlaufHead("Verpflegung lange Einheiten", `${read.weeks} Wochen · KH pro Stunde, Ziel gestrichelt`), sessions.map(nutritionFuellingRow)),
    nutritionProductsCard(read)].filter(Boolean)
    : [h("p", "tab-sync-detail", `Keine langen Einheiten in den letzten ${read.weeks} Wochen.`)]));
}

// The Verpflegung tab (#4984): the race week card and the sessions' own read, both drawn from the device's last
// answer at once. A read after a saved mark (`fresh`) does not draw the stored one first; a failed read leaves
// what is shown and says so.
async function loadNutritionFuelling(isCurrent, fresh = false, throwOnError = false) {
  const cacheEpoch = viewCacheEpoch;
  const status = document.querySelector("#nutritionFuellingStatus");
  if (!fresh) showCachedNutritionView(NUTRITION_FUELLING_PATH, renderNutritionFuelling);
  const shown = document.querySelector("#nutritionFuellingCards").childElementCount > 0;
  if (!shown) status.textContent = "Verpflegung wird geladen…";
  if (!fresh) void loadNutritionRace(isCurrent);
  try {
    const read = await api(NUTRITION_FUELLING_PATH);
    if (!isCurrent()) return;
    renderNutritionFuelling(read);
    rememberViewCache(NUTRITION_FUELLING_PATH, read, cacheEpoch);
    if (!shown) status.textContent = "";
  } catch (error) {
    if (!isCurrent()) return;
    status.textContent = shown ? `Gespeicherter Stand. Aktualisierung fehlgeschlagen: ${error.message}` : `Verpflegung konnte nicht geladen werden: ${error.message}`;
    if (throwOnError) throw error;
  }
}

// The parts that depend on the energy goal, drawn again when the read that holds it arrives.
function renderNutritionGoalParts(week) {
  // The period's aim and, for the 28 days, each day of today's week's own deficit come from its fit scale (#4580).
  const fit = energyRead?.fit_scale?.[verlaufPeriod().key];
  const goal = energyRead?.goal ? { ...energyRead.goal, aim_kcal: fit?.goal_aim_kcal, day_aims: fit?.goal_days } : null;
  document.querySelector("#nutritionWeekBalance").replaceChildren(nutritionBalanceCard(week, goal));
  const chartDays = nutritionChartDays(week.days);
  const scale = Math.max(1, ...chartDays.flatMap((day) => [day.intake_kcal, day.expenditure_kcal].filter((value) => Number.isFinite(value) && value >= 0)));
  document.querySelector("#nutritionWeekChart").replaceChildren(nutritionChartHead(week.days.length > 28),
    ...nutritionChartRows(chartDays).map((entry) => (entry.empty ? nutritionEmptyRunRow(entry) : nutritionChartDayRow(entry.day, scale, goal))));
}

let nutritionWeekShown = null;

function renderNutritionWeek(week) {
  nutritionWeekShown = week;
  document.querySelector("#nutritionWeekStatus").textContent = "";
  document.querySelector("#nutritionWeekMacros").replaceChildren(nutritionMacroCard(week));
  document.querySelector("#nutritionWeekChartHeading").textContent = week.days.length > 28 ? "Wochendurchschnitte" : "Tagesverlauf";
  // The head names how many days the energy model counts (#4922).
  const counted = week.days.some((day) => day.day_status && day.day_status.reason !== "no_entries") ?` · ${week.counted_days} von ${week.days.length} Tagen zählen` : "";
  document.querySelector("#nutritionWeekChartPeriod").textContent = verlaufPeriod().label + counted;
  document.querySelector("#nutritionWeekChartSection").hidden = false;
  renderNutritionAudit(week);
  // The fit cards, the Bilanz and the rows, which take the goal from the same read.
  renderNutritionFit();
  // Days without data are one row per run, as in the chart: a year is not 365 rows of "–".
  document.querySelector("#nutritionWeekDays").replaceChildren(...nutritionChartRows(week.days).map((entry) => {
    if (entry.empty) return h("tr", null, h("th", { scope: "row" }, nutritionRunLabel(entry)), h("td", { colSpan: 3 }, "keine Daten"));
    const { day } = entry;
    return h("tr", null, h("th", { scope: "row" }, nutritionDayLabel(day.date)),
      ...["intake_kcal", "expenditure_kcal", "balance_kcal"].map((key) => h("td", null, day[key] == null ? "–" : nutritionWeekValue(day[key], "", key === "balance_kcal"))));
  }));
  document.querySelector("#nutritionWeekDetails").hidden = false;
}

// Renders the last loaded response at once; the fresh response replaces it.
function showCachedNutritionView(path, renderView) {
  const cached = readViewCache(path);
  if (!cached) return false;
  try {
    renderView(cached);
    return true;
  } catch { return false; }
}

function isCurrentNutritionWeekLoad(sequence, generation, cacheEpoch, expectedRoute, expectedView) {
  return sequence === nutritionLoadSequence
    && generation === state.sessionGeneration
    && cacheEpoch === viewCacheEpoch
    && (!expectedRoute || state.route === expectedRoute)
    && (!expectedView || nutritionHistoryPeriod === expectedView);
}

async function loadNutritionWeek(sequence, generation, preserve = false, expectedRoute = null, expectedView = null, throwOnError = false) {
  const path = `/api/nutrition/week?days=${verlaufPeriod().days}`;
  renderNutritionHistoryPeriod();
  const cacheEpoch = viewCacheEpoch;
  const status = document.querySelector("#nutritionWeekStatus");
  const cached = showCachedNutritionView(path, renderNutritionWeek);
  if (!cached && !preserve) {
    status.textContent = "Wochenübersicht wird geladen…";
    nutritionWeekShown = null;
    document.querySelector("#nutritionWeekBalance").replaceChildren();
    document.querySelector("#nutritionWeekMacros").replaceChildren();
    document.querySelector("#nutritionWeekDays").replaceChildren();
    document.querySelector("#nutritionWeekChart").replaceChildren();
    document.querySelector("#nutritionWeekChartSection").hidden = true;
    document.querySelector("#nutritionWeekAudit").replaceChildren();
    document.querySelector("#nutritionWeekDetails").hidden = true;
  }
  try {
    const week = await api(path);
    if (!isCurrentNutritionWeekLoad(sequence, generation, cacheEpoch, expectedRoute, expectedView)) return;
    renderNutritionWeek(week);
    rememberViewCache(path, week, cacheEpoch);
  } catch (error) {
    if (isCurrentNutritionWeekLoad(sequence, generation, cacheEpoch, expectedRoute, expectedView)) {
      status.textContent = cached
        ? `Gespeicherter Stand. Aktualisierung fehlgeschlagen: ${error.message}`
        : `Wochenübersicht konnte nicht geladen werden: ${error.message}`;
    }
    if (throwOnError) throw error;
  }
}

function isCurrentNutritionDayLoad(sequence, generation, cacheEpoch, dateInput, expectedRoute, expectedDate) {
  return sequence === nutritionLoadSequence
    && generation === state.sessionGeneration
    && cacheEpoch === viewCacheEpoch
    && (!expectedRoute || state.route === expectedRoute)
    && (!expectedDate || dateInput.value === expectedDate);
}

// The energy card's "gegessen" and its digestion come from its own read: once the day's entries
// differ from the ones that read was drawn beside (kcal, macros, flags), it reads again, so no
// card shows the old intake (#3852).
let energyIntakeKey = null;

function nutritionIntakeKey(day) {
  // The session link does not change the energy card (#4912).
  const entries = (day.entries || []).map((entry) => ({ ...entry, session: undefined }));
  return JSON.stringify([day.date, day.total_kcal, entries]);
}

// "Heute · Montag" or "Montag": the diary's date names its weekday (#4037).
function nutritionDayName(date, today) {
  const weekday = new Intl.DateTimeFormat("de-DE", { weekday: "long", timeZone: "UTC" }).format(new Date(`${date}T12:00:00Z`));
  return date === today ? `Heute · ${weekday}` : weekday;
}

// The caption follows the field wherever the field changes; an empty field is today.
function syncNutritionDateName() {
  const today = todayIso();
  const shown = document.querySelector("#nutritionDate").value || today;
  document.querySelector("#nutritionDateName").textContent = nutritionDayName(shown, today);
  // "Heute" has nothing to do while today is shown; the caption already says "Heute".
  document.querySelector("#nutritionToday").disabled = shown === today;
}

// Draft meals reach from today this many days ahead, as the server's draft window (#4994).
const NUTRITION_DRAFT_DAYS = 7;
// The diary day shown, for the "Tag kopieren" sheet (#5004).
let nutritionShownDay = null;

// "+ Mahlzeit" up to today (#4304) and "+ Entwurf" with "Wochenvorlagen" for today to today + 7 (#4978, #5004);
// "Tag kopieren" on a past day with eaten meals. A day of null shows none.
// "Mahlzeitenvorschläge" off in Körper (#5085) takes every way to a draft away; the server hides the drafts.
function nutritionDraftsOn() {
  return state.data?.profile?.meal_drafts !== "off";
}

function setNutritionAddButtons(day, eaten = false) {
  const today = todayIso();
  const draftDay = nutritionDraftsOn() && day !== null && day >= today && day <= addDateKey(today, NUTRITION_DRAFT_DAYS);
  document.querySelector("#nutritionAddMeal").hidden = day === null || day > today;
  document.querySelector("#nutritionAddDraft").hidden = !draftDay;
  document.querySelector("#nutritionWeekTemplates").hidden = !draftDay;
  document.querySelector("#nutritionCopyDay").hidden = !nutritionDraftsOn() || day === null || day >= today || !eaten;
  if (day === null) document.querySelector("#nutritionShopping").hidden = true;
}

function renderNutritionDay(shown) {
  // A day cached before "Mahlzeitenvorschläge" went off keeps no drafts and no plan (#5085).
  const day = nutritionDraftsOn() ? shown : { ...shown, drafts: [], plan: null };
  document.querySelector("#nutritionDate").value = day.date;
  syncNutritionDateName();
  const intake = nutritionIntakeKey(day);
  // Another day is read again by the energy card itself (#3395); only a changed intake of the
  // same day drops the read here, so a day switch starts one read, not two.
  if (energyIntakeKey !== null && energyIntakeKey !== intake && JSON.parse(energyIntakeKey)[0] === day.date) resetEnergy();
  energyIntakeKey = intake;
  // The energy card reads the day's plan for its row "mit Plan" (#5069).
  nutritionShownDay = day;
  renderDiaryEnergy();
  // Load and sync messages stay in the status line on top; an empty or future day says so below the
  // energy cards, where the meal list would be, and offers no button (athlete, #4265, #4037).
  document.querySelector("#nutritionStatus").textContent = "";
  const empty = document.querySelector("#nutritionEmptyDay");
  empty.textContent = day.date > todayIso() ? "Dieser Tag liegt in der Zukunft." : "Noch keine Mahlzeiten erfasst.";
  const drafts = Array.isArray(day.drafts) ? day.drafts : [];
  empty.hidden = Boolean(day.entry_count || drafts.length);
  // "+ Mahlzeit" under the day's meals or its status sentence (#4304); a future day takes none.
  setNutritionAddButtons(day.date, Boolean(day.entry_count));
  // An empty day shows no row of "nicht erfasst" tiles (athlete decision, #3936 G-13).
  const totals = document.querySelector("#nutritionTotals");
  totals.replaceChildren();
  totals.hidden = !day.entry_count && !(drafts.length && !day.plan);
  if (day.entry_count) appendNutritionTotals(totals, day);
  appendNutritionMacroNote(totals, Number(day.entries_without_macros) || 0);
  void renderNutritionShopping(day.date);
  // Draft meals of a meal plan count in no total (#4932): one line under the totals, unless "Tag mit Plan" names them.
  if (drafts.length && !day.plan) {
    // Today's drafts past their time without "Gegessen" count nowhere (#5032).
    const planned = drafts.filter((item) => !item.missed).reduce((sum, item) => sum + (Number(item.kcal) || 0), 0);
    totals.append(h("p", "nutrition-draft-total", `Geplant: + ${AppFormat.number(planned, { digits: 0 })} kcal`));
  }
  // "Tag mit Plan" stands closed under "Offene Kalorien", the food groups closed above the meals (#5069, #5085).
  document.querySelector("#nutritionPlan").replaceChildren(...(drafts.length && day.plan ? [nutritionPlanFold(day.plan)] : []));
  document.querySelector("#nutritionGroups").replaceChildren();
  // Drafts stand between the eaten meals by their time (athlete, layout A).
  const cards = [...day.entries.map((item) => [item, nutritionCard(item, false, day.sessions)]), ...drafts.map((item) => [item, nutritionDraftCard(item)])];
  cards.sort(([a], [b]) => String(a.logged_at).localeCompare(String(b.logged_at)));
  document.querySelector("#nutritionEntries").replaceChildren(...cards.map(([, card]) => card));
  // The week's food groups and the new dishes come after the day is drawn, from their own read (#4993, #4732).
  if (drafts.length && day.plan) void renderNutritionPlanGroups(day);
}

// The weekly floors of "Tag mit Plan" (#4993), one row per floor: what the plan week (today to today + 6, eaten
// and planned) holds of it by the known grams, against the floor, with a bar capped at the floor. A floor not yet
// reached says how many meals are unknown, as the known grams alone may fall short. No verdict, no score.
const NUTRITION_PLAN_FLOORS = [["vegetables_fruit", "Obst und Gemüse"], ["nuts_seeds", "Nüsse und Samen"], ["plant_oil", "Pflanzenöl"], ["legumes", "Hülsenfrüchte"], ["fish", "Fisch"]];

function nutritionGroupList({ floors, fat_sources: fat, saturated, unknown } = {}) {
  const noun = (count) => (count === 1 ? "Eintrag" : "Einträge");
  const rows = NUTRITION_PLAN_FLOORS.filter(([key]) => floors?.[key]).map(([key, label]) => {
    const { known_g: known, floor_g: floor } = floors[key];
    const share = Math.min(100, Math.max(0, (known / floor) * 100));
    const bar = h("i");
    bar.style.width = `${share}%`;
    const entries = unknown?.entries ?? 0;
    const note = known < floor && entries > 0 ? h("small", null, `${entries} ${noun(entries)} unbekannt`) : null;
    return h("li", "grp-row", h("span", null, label), h("strong", null, `${AppFormat.number(known, { digits: 0 })} von ${AppFormat.number(floor, { digits: 0 })} g`),
      h("div", { className: "grp-bar", "aria-hidden": "true" }, bar), note);
  });
  if (!rows.length) return [];
  // Information beside the floors, without a bar.
  const share = fat?.share_of_fat_pct == null ? "" : ` · ${fat.share_of_fat_pct} % des Fetts`;
  const source = fat?.g > 0 ? [h("p", "grp-fat", `Fettquellen ${AppFormat.number(fat.g, { digits: 0 })} g${share}`)] : [];
  // Saturated fat from the labels that state it (#5045): its share of the fat they carry, no threshold, no colour.
  const open = saturated?.entries_without > 0 ? ` · ${saturated.entries_without} ${noun(saturated.entries_without)} ohne Angabe` : "";
  const fats = saturated?.known_fat_g > 0
    ? [h("p", "grp-fat", `Gesättigte Fettsäuren ${saturated.share_of_known_fat_pct} % des bekannten Fetts (${AppFormat.number(saturated.g, { digits: 0 })} von ${AppFormat.number(saturated.known_fat_g, { digits: 0 })} g)${open}`)]
    : [];
  return [h("ul", "grp-list", ...rows), ...source, ...fats];
}

// "neu" on a draft whose foods no confirmed meal ever used (#4993); the foods are in its accessible label.
function nutritionNewChip(names) {
  const chip = createStatusChip("neu");
  chip.setAttribute("role", "img");
  chip.setAttribute("aria-label", `neu: ${names.join(", ")}`);
  return chip;
}

let nutritionPlanGroupReads = 0;

async function renderNutritionPlanGroups(day) {
  const read = ++nutritionPlanGroupReads;
  const generation = state.sessionGeneration;
  let found;
  try {
    found = await api(`/api/nutrition/plan/groups?date=${encodeURIComponent(day.date)}`);
  } catch {
    return;
  }
  // A newer read, another day or a new session replaces this answer; a failed or offline read leaves the day as drawn.
  if (read !== nutritionPlanGroupReads || generation !== state.sessionGeneration || nutritionShownDay !== day) return;
  const list = nutritionGroupList(found);
  document.querySelector("#nutritionGroups").replaceChildren(...(list.length ? [diaryFold("groups", "Lebensmittelgruppen", null, ...list)] : []));
  for (const card of document.querySelectorAll("#nutritionEntries .nutrition-draft")) {
    const names = found.new_foods?.[card.dataset.entryId];
    if (names?.length) card.querySelector("h3").append(" ", nutritionNewChip(names));
  }
}

// "Tag mit Plan" (#4978): what the day holds and plans (eaten + drafts) against its targets, as the MCP tool
// check_meal_plan answers for the same day. The targets are the whole day's, as today's "Offene Kalorien"
// (#5109), and each tile names the distance, "noch 400 kcal" or "1.777 kcal darüber" (#5032).
function nutritionPlanTiles(plan) {
  const grams = (value) => (value === null || value === undefined ? null : `${AppFormat.number(value, { digits: 0 })} g`);
  const against = (key) => plan.against_targets?.[key] || {};
  // A single target (kcal, the athlete's protein): within 5 % counts as reached.
  const single = (check, format) => {
    if (check.value === null || check.value === undefined || !check.target) return [format(check.value), check.target ? `Ziel ganzer Tag ${format(check.target)}` : "kein Ziel", "nicht bekannt"];
    const gap = check.value - check.target;
    let where = "erreicht";
    if (Math.abs(gap) > 0.05 * check.target) where = gap < 0 ? `noch ${format(-gap)}` : `${format(gap)} darüber`;
    return [format(check.value), `Ziel ganzer Tag ${format(check.target)}`, where];
  };
  const range = (check) => {
    const target = Array.isArray(check.target) ? `Ziel ganzer Tag ${check.target[0]}–${check.target[1]} g` : "kein Ziel";
    const where = { below: `noch ${grams(check.by)}`, within: "im Bereich", above: `${grams(check.by)} darüber` }[check.status] || "nicht bekannt";
    return [grams(check.value), target, where];
  };
  const kcal = (value) => (value === null || value === undefined ? "–" : `${AppFormat.number(value, { digits: 0 })} kcal`);
  const rows = [
    ["Energie", ...single(against("kcal"), kcal)],
    ["Kohlenhydrate", ...range(against("carbs_g"))],
    ["Protein", ...single(plan.protein_target || {}, (value) => grams(value) || "–")],
    ["Fett", ...range(against("fat_g"))],
  ];
  // Energy availability and the planned deficit (#4997), only where the plan carries them; no verdict.
  const { energy_availability: ea, planned_deficit: deficit } = plan;
  if (ea) {
    const line = { below_30: "unter 30", below_45: "unter 45" }[ea.status];
    rows.push(["Energieverfügbarkeit", `${AppFormat.number(ea.kcal_per_kg_ffm, { digits: 0 })} kcal/kg`, "geplant", line, "Training geschätzt"]);
  }
  if (deficit) rows.push(["Defizit mit Plan", ...nutritionPlanDeficit(deficit, against("kcal"), kcal)]);
  return h("section", { className: "nutrition-plan", "aria-label": "Tag mit Plan" },
    plan.target_changed ? h("p", "tab-sync-detail nutrition-plan-changed", nutritionPlanChangedText(plan.target_changed)) : null,
    ...rows.map(([label, value, ...lines]) => h("div", "nutrition-plan-tile", h("small", null, label), h("strong", null, value ?? "–"), h("small", null, lines.filter(Boolean).join(" · ")))),
    plan.evening_carbs ? h("p", "nutrition-plan-evening", nutritionEveningText(plan.evening_carbs)) : null);
}

// The deficit the plan yields (#5085): the whole day's target lies the day's deficit below the expected total, so
// the expected total less eaten and planned is the target's deficit plus what the plan leaves of the target.
function nutritionPlanDeficit(deficit, check, kcal) {
  const aim = deficit.protected ? "geschützter Tag: Ziel ohne Defizit" : `Ziel ${kcal(deficit.kcal)} · kein geschützter Tag`;
  if (check.value == null || !check.target) return ["–", aim];
  const left = deficit.kcal + check.target - check.value;
  if (left > 0) return [kcal(left), aim];
  return ["kein Defizit", left < 0 ? `${kcal(-left)} Überschuss · ${aim}` : aim];
}

// "Tag mit Plan" closed by default with its state kept as the diary's other blocks (#5085): the row "Offene Kalorien
// mit Plan" over the tiles, the head naming the distance to the whole day's target and a target changed since planning.
function nutritionPlanFold(plan) {
  const check = plan.against_targets?.kcal;
  const kcal = (value) => `${AppFormat.number(value, { digits: 0 })} kcal`;
  let distance = null;
  if (check?.value != null && check.target) {
    const rest = check.target - check.value;
    distance = rest < 0 ? `${kcal(-rest)} über Ziel` : `noch ${kcal(rest)}`;
  }
  const hint = [distance, plan.target_changed ? "Ziel geändert" : null].filter(Boolean).join(" · ");
  return diaryFold("plan", "Tag mit Plan", hint, energyPlanGoal(plan), nutritionPlanTiles(plan));
}

// The evening before a long or hard session (#5060): the dinner's carbohydrate minimum and what the day's dinner
// holds, eaten and planned, as the plan pack and check_meal_plan state them (#4999). Information, no verdict.
function nutritionEveningText({ session, reason, min_g: min, carbs_g: carbs }) {
  const grams = (value) => `${AppFormat.number(value, { digits: 0 })} g`;
  const before = session || (reason === "long" ? "langer Einheit" : "harter Einheit");
  const minimum = min == null ? "1,5 g/kg" : grams(min);
  return `Abend vor ${before}: Abendessen ≥ ${minimum} KH · geplant ${carbs == null ? "nicht bekannt" : grams(carbs)}`;
}

// The day's target moved since its drafts were planned (#4994): the old and the new kcal and carbohydrates.
// The server names what moved (`fields`), so a few grams of a weigh-in's drift never show.
function nutritionPlanChangedText({ planned_with: before = {}, now = {}, fields = [] }) {
  const kcal = (value) => AppFormat.number(value, { digits: 0 });
  const range = (value) => (Array.isArray(value) ? `${value[0]}–${value[1]}` : "–");
  const parts = [];
  if (fields.includes("kcal")) parts.push(`${kcal(before.kcal)} → ${kcal(now.kcal)} kcal`);
  if (fields.includes("carbs_g")) parts.push(`Kohlenhydrate ${range(before.carbs_g)} → ${range(now.carbs_g)} g`);
  return `Ziel geändert seit Planung: ${parts.join(" · ")}`;
}

// A draft meal of a meal plan (#4932): dashed, marked "Entwurf"; "Gegessen" takes it over at the tap's time.
function nutritionDraftCard(item) {
  const card = nutritionCard(item, false);
  card.classList.add("nutrition-draft");
  // A draft of today past its time, not taken over: greyed, counted nowhere, gone at the day's end (#5032).
  if (item.missed) card.classList.add("nutrition-draft-missed");
  card.querySelector("h3").append(" ", createStatusChip(item.missed ? "nicht übernommen" : "Entwurf"));
  card.dataset.entryId = item.id;
  const actions = h("div", "nutrition-draft-actions");
  if (item.meal_date <= todayIso()) {
    const eaten = h("button", { type: "button", className: "push-button" }, "Gegessen");
    eaten.addEventListener("click", () => void confirmNutritionDraft(item, eaten));
    actions.append(eaten);
  }
  // The draft's foods and amounts open the composer of a saved meal (#4993); saving it is the usual save.
  const keep = h("button", { type: "button", className: "secondary-button" }, "Als Mahlzeit speichern");
  keep.addEventListener("click", () => void openNutritionComposeFromDraft(item, keep));
  actions.append(keep);
  card.append(actions);
  return card;
}

async function confirmNutritionDraft(item, button) {
  const status = document.querySelector("#nutritionStatus");
  const reload = () => { resetEnergy(); return loadNutrition({ preserve: true }); };
  setSaving(button, true);
  try {
    const result = await api("/api/nutrition/entry/confirm", { method: "POST", body: JSON.stringify({ id: item.id }) });
    await reload();
    showNutritionReceipt(status, "Als gegessen erfasst.", result.change, reload);
  } catch (error) {
    setSaving(button, false);
    status.textContent = `Entwurf konnte nicht übernommen werden: ${error.message}`;
  }
}

function showNutritionDayLoadError(status, cached, error, dateInput, requestedDate) {
  if (cached) {
    status.textContent = `Gespeicherter Stand. Aktualisierung fehlgeschlagen: ${error.message}`;
    return;
  }
  // The requested day stays in the date field so ← and → still have a day to move from.
  document.querySelector("#nutritionEmptyDay").hidden = true;
  setNutritionAddButtons(null);
  dateInput.value = requestedDate;
  syncNutritionDateName();
  const retry = h("button", { type: "button", className: "secondary-button" }, "Erneut laden");
  retry.addEventListener("click", () => void loadNutrition());
  status.textContent = `Ernährung konnte nicht geladen werden: ${error.message}`;
  status.append(h("br"), retry);
}

async function loadNutrition({ preserve = false, expectedRoute = null, expectedDate = null, throwOnError = false } = {}) {
  const sequence = ++nutritionLoadSequence;
  const generation = state.sessionGeneration;
  if (state.route === "nutrition/body") return;
  if (state.route === "nutrition/week") return loadNutritionWeek(sequence, generation, preserve, expectedRoute, expectedDate, throwOnError);
  if (state.route === "nutrition/fuelling") {
    const cacheEpoch = viewCacheEpoch;
    return loadNutritionFuelling(() => isCurrentNutritionWeekLoad(sequence, generation, cacheEpoch, expectedRoute, null), false, throwOnError);
  }
  const dateInput = document.querySelector("#nutritionDate");
  const status = document.querySelector("#nutritionStatus");
  const path = dateInput.value ? `/api/nutrition/day?date=${encodeURIComponent(dateInput.value)}` : "/api/nutrition/day";
  // A start without a date asks for today, so its cached view is keyed by today.
  const cacheEpoch = viewCacheEpoch;
  const requestedDate = dateInput.value || todayIso();
  const cacheKey = `/api/nutrition/day?date=${encodeURIComponent(requestedDate)}`;
  const cached = showCachedNutritionView(cacheKey, renderNutritionDay);
  // The race week card on top of the diary: one read per load, the diary does not wait for it (#4913).
  void loadNutritionRace(() => isCurrentNutritionDayLoad(sequence, generation, cacheEpoch, dateInput, expectedRoute, expectedDate));
  if (!cached && !preserve) {
    status.textContent = "Ernährung wird geladen…";
    document.querySelector("#nutritionEmptyDay").hidden = true;
    setNutritionAddButtons(null);
    document.querySelector("#nutritionEntries").replaceChildren();
    document.querySelector("#nutritionTotals").replaceChildren();
  }
  try {
    const day = await api(path);
    if (!isCurrentNutritionDayLoad(sequence, generation, cacheEpoch, dateInput, expectedRoute, expectedDate)) return;
    renderNutritionDay(day);
    rememberViewCache(`/api/nutrition/day?date=${encodeURIComponent(day.date)}`, day, cacheEpoch);
  } catch (error) {
    if (isCurrentNutritionDayLoad(sequence, generation, cacheEpoch, dateInput, expectedRoute, expectedDate)) {
      showNutritionDayLoadError(status, cached, error, dateInput, requestedDate);
      if (throwOnError) throw error;
    }
  }
}

document.querySelector("#nutritionDate").addEventListener("change", () => { syncNutritionDateName(); void loadNutrition(); });
for (const [id, offset] of [["nutritionPrevious", -1], ["nutritionNext", 1]]) {
  document.getElementById(id).addEventListener("click", () => {
    const input = document.querySelector("#nutritionDate");
    if (!input.value) return;
    const day = new Date(`${input.value}T12:00:00Z`);
    day.setUTCDate(day.getUTCDate() + offset);
    input.value = day.toISOString().slice(0, 10);
    syncNutritionDateName();
    void loadNutrition();
  });
}
document.querySelector("#nutritionToday").addEventListener("click", () => { document.querySelector("#nutritionDate").value = ""; syncNutritionDateName(); void loadNutrition(); });

const nutritionRefresh = AppViewRefresh.create({
  api,
  waitForJob: (...args) => waitForSyncJob(...args),
  getRoute: () => state.route,
  getRequest: (route) => {
    const path = "/api/nutrition/refresh";
    if (route === "nutrition/products") return { path, body: { area: "products" } };
    if (route === "nutrition/body") return { path, body: { area: "body" } };
    if (route === "nutrition/week" || route === "nutrition/fuelling") return { path, body: { area: "week", days: verlaufPeriod().days } };
    return { path, body: { area: "diary", date: document.querySelector("#nutritionDate").value || todayIso() } };
  },
  getViewKey: (route) => {
    if (route === "nutrition/week") return nutritionHistoryPeriod;
    if (route === "nutrition/diary") return document.querySelector("#nutritionDate").value;
    if (route === "nutrition/products") return document.querySelector("#nutritionProductQuery").value.trim();
    return null;
  },
  reload: (route, request) => {
    if (route === "nutrition/products") {
      const query = document.querySelector("#nutritionProductQuery").value.trim();
      return loadNutritionProducts(query, { background: true, throwOnError: true, refresh: true, expectedQuery: query });
    }
    if (route === "nutrition/body") resetSkinfolds();
    if (route === "nutrition/body") return api("/api/body/history").then((result) => {
      if (state.route !== route) return;
      state.data.body_history = result;
      renderBodyAnalysis(state.data.body_history);
    });
    if (route === "nutrition/week") return loadNutrition({ preserve: true, expectedRoute: route, expectedDate: nutritionHistoryPeriod, throwOnError: true });
    if (route === "nutrition/fuelling") return loadNutrition({ preserve: true, expectedRoute: route, throwOnError: true });
    // The diary holds the energy table since #3252, so its refresh reads it again too.
    resetEnergy();
    return loadNutrition({ preserve: true, expectedRoute: route, expectedDate: document.querySelector("#nutritionDate").value, throwOnError: true });
  },
  button: document.querySelector("#nutritionRefreshButton"),
  status: document.querySelector("#nutritionRefreshStatus"),
});
document.querySelector("#nutritionRefreshButton").addEventListener("click", () => void nutritionRefresh());

function resetNutritionView() {
  resetSkinfolds();
  ++nutritionLoadSequence;
  ++nutritionProductLoadSequence;
  nutritionLookupResultShown = false;
  nutritionProductSectionsOpen.favorites = nutritionProductSectionsOpen.all = false;
  nutritionProductSearchShown = "";
  nutritionProductSectionsBeforeSearch = null;
  clearNutritionOnlineSearch();
  stopNutritionBarcode();
  document.querySelector("#nutritionBarcodeDialog")?.close();
  document.querySelector("#nutritionProductUseDialog")?.close();
  nutritionProductForUse = null;
  document.querySelector("#nutritionDate").value = "";
  syncNutritionDateName();
  nutritionWeekShown = null;
  for (const id of ["nutritionFuellingCards", "nutritionFuellingStatus", "nutritionWeekBalance", "nutritionWeekStatus", "nutritionWeekMacros", "nutritionWeekDays", "nutritionWeekChart", "nutritionWeekAudit", "nutritionRace", "nutritionRacePointer","nutritionEntries", "nutritionRelog", "nutritionTotals", "nutritionEnergy", "nutritionPlan", "nutritionEnergyMore", "nutritionGroups", "nutritionStatus", "nutritionEmptyDay", "nutritionProducts", "nutritionLookupResult", "nutritionProductStatus"]) document.getElementById(id)?.replaceChildren();
  document.querySelector("#nutritionEmptyDay").hidden = true;
  setNutritionAddButtons(null);
  document.querySelector("#nutritionLookupResult").hidden = true;
  document.querySelector("#nutritionWeekChartSection").hidden = true;
  const editor = document.querySelector("#nutritionExtraction"); if (editor) { editor.replaceChildren(); editor.hidden = true; }
  const query = document.querySelector("#nutritionProductQuery"); if (query) query.value = "";
}

let nutritionBarcodeStream = null;
let nutritionBarcodeFrame = null;
let nutritionBarcodeDetector = null;
let nutritionBarcodeSession = 0;
let nutritionProductForUse = null;
let nutritionProductUseSequence = 0;
let nutritionProductLoadSequence = 0;
let nutritionLookupResultShown = false;

function nutritionProductValue(value) {
  return value == null || value === "" ? "" : String(value);
}

function nutritionDatabaseSource(source) {
  if (source === "Open Food Facts" || source === "open_food_facts") return "open_food_facts";
  if (source === "Yazio" || source === "yazio") return "yazio";
  return source || "packaging_label";
}

function normalizeNutritionProduct(product = {}) {
  const per100 = product.per_100 || {};
  const source = nutritionDatabaseSource(product.source);
  const normalized = {
    ...product,
    brand: product.brand || product.brands || "",
    kcal: product.kcal ?? per100.kcal ?? null,
    carbs_g: product.carbs_g ?? per100.carbs_g ?? null,
    protein_g: product.protein_g ?? per100.protein_g ?? null,
    fat_g: product.fat_g ?? per100.fat_g ?? null,
    sugar_g: product.sugar_g ?? per100.sugar_g ?? null,
    fiber_g: product.fiber_g ?? per100.fiber_g ?? null,
    salt_g: product.salt_g ?? per100.salt_g ?? null,
    saturated_fat_g: product.saturated_fat_g ?? per100.saturated_fat_g ?? null,
    confidence: product.confidence ?? product.extraction_confidence ?? null,
    source_url: product.source_url || "",
    source,
  };
  // A stored database entry is a product with an id of its own; only a live lookup hit has none.
  if (product.origin) return normalized;
  if (source === "open_food_facts" && String(product.id || "").startsWith("off:")) {
    normalized.external_id = normalized.external_id || product.id;
    const barcode = /^off:(\d{8,14})$/.exec(String(product.id));
    if (barcode && !normalized.barcode) normalized.barcode = barcode[1];
    delete normalized.id;
  }
  if (source === "yazio" && String(product.id || "").startsWith("yazio:")) {
    normalized.external_id = normalized.external_id || product.id;
    delete normalized.id;
  }
  return normalized;
}

function nutritionProductForm(product = {}) {
  const form = h("form", "nutrition-product-form");
  form.innerHTML = `<input name="id" type="hidden"><input name="source" type="hidden"><input name="source_url" type="hidden"><input name="external_id" type="hidden"><input name="provenance" type="hidden"><input name="warnings" type="hidden"><label>Marke<input name="brand" maxlength="120"></label><label>EAN/GTIN<input name="barcode" inputmode="numeric" pattern="[0-9]{8,14}" maxlength="14"></label><div class="nutrition-product-grid"><label>Name<input name="name" required maxlength="160"></label><label>kcal<input name="kcal" type="number" min="0" step="any"></label><label>Kohlenhydrate (g)<input name="carbs_g" type="number" min="0" step="any"></label><label>Protein (g)<input name="protein_g" type="number" min="0" step="any"></label><label>Fett (g)<input name="fat_g" type="number" min="0" step="any"></label><label>Bezugsmenge<input name="basis_amount" type="number" min="0.1" step="0.1" value="100"></label><label>Einheit<select name="basis_unit"><option value="g">pro 100 g</option><option value="ml">pro 100 ml</option><option value="portion">pro Portion</option></select></label><label data-product-size="portion"><span data-size-label="Portion">Portion (g)</span><input name="portion_amount" type="number" min="0.1" max="10000" step="any"></label><label data-product-size="package"><span data-size-label="Packung">Packung (g)</span><input name="package_amount" type="number" min="0.1" max="10000" step="any"></label></div><p class="fine-print" data-extraction-confidence></p><ul class="nutrition-warning-checklist" data-extraction-warnings aria-label="Hinweise zur Prüfung" hidden></ul><div class="nutrition-actions"><button type="submit" class="push-button">Produkt lokal speichern</button><button type="button" class="secondary-button" data-product-cancel>Abbrechen</button></div>`;
  populateNutritionProductFields(form, product);
  form.elements.source.value = product.source || "packaging_label";
  form.append(h("input", { name: "confidence", type: "hidden", value: nutritionProductValue(product.confidence) }));
  form.elements.basis_amount.required = true;
  form.elements.basis_unit.required = true;
  setNutritionProductBasis(form, product);
  form.dataset.sizeUnit = form.elements.basis_unit.value;
  form.elements.basis_unit.addEventListener("change", () => {
    // A size counts in the unit it was typed in: it stays when the first unit is chosen and goes when the unit changes
    // or becomes a portion, which takes none; a hidden value could fail validation where no one sees it.
    const unit = form.elements.basis_unit.value;
    if ((form.dataset.sizeUnit && form.dataset.sizeUnit !== unit) || unit === "portion") for (const name of ["portion_amount", "package_amount"]) form.elements[name].value = "";
    form.dataset.sizeUnit = unit;
    syncNutritionProductSizes(form);
  });
  syncNutritionProductSizes(form);
  setNutritionProductMetadata(form, product);
  setNutritionProductConfidence(form, product);
  setNutritionProductSources(form, product);
  if (product.origin && nutritionIsDatabaseProduct(product)) lockNutritionDatabaseFields(form);
  form.dataset.values = nutritionProductValues(form);
  return form;
}

// The values a saved meal prices from; a save that changes one may offer to correct the past meals (#4926).
function nutritionProductValues(form) {
  return JSON.stringify([...Object.keys(NUTRITION_FIELD_NAMES), "basis_amount", "basis_unit"].map((key) => form.elements.namedItem(key)?.value ?? ""));
}

// A database owns name, brand, EAN and basis of its entry: shown, not editable.
function lockNutritionDatabaseFields(form) {
  form.dataset.database = "true";
  for (const name of ["name", "brand", "barcode", "basis_amount", "basis_unit"]) form.elements[name].disabled = true;
  form.querySelector("[data-product-caffeine]").hidden = true;
  form.querySelector("[data-product-group]").hidden = true;
  // Portion and package sizes stay the athlete's to edit (#4440).
  syncNutritionProductSizes(form);
  // The values come from the database, not from a label photo.
  for (const hint of form.querySelectorAll("p.fine-print")) hint.hidden = true;
  form.querySelector('button[type="submit"]').textContent = "Nährwerte speichern";
}

function populateNutritionProductFields(form, product) {
  for (const [key, value] of Object.entries(product)) {
    const field = form.elements.namedItem(key);
    if (field) field.value = nutritionProductValue(value);
  }
  const grid = form.querySelector(".nutrition-product-grid");
  for (const [key, label] of [["sugar_g", "Zucker (g)"], ["fiber_g", "Ballaststoffe (g)"], ["salt_g", "Salz (g)"], ["saturated_fat_g", "Gesättigte Fettsäuren (g)"], ["caffeine_mg", "Koffein (mg)"]]) {
    const field = h("label", null, label, h("input", { name: key, type: "number", min: "0", max: key === "caffeine_mg" ? "1000" : undefined, step: "any", value: nutritionProductValue(product[key]) }));
    // A database food holds no caffeine of its own: the athlete's value belongs to an own product (#4930).
    if (key === "caffeine_mg") field.dataset.productCaffeine = "";
    grid.append(field);
  }
  // The athlete's own tag; without one the group comes from the food's database code (#4993).
  const options = [h("option", { value: "" }, "automatisch"), ...Object.entries(NUTRITION_FOOD_GROUPS).map(([key, label]) => h("option", { value: key, selected: key === product.food_group }, label))];
  const group = h("label", null, "Lebensmittelgruppe", h("select", { name: "food_group" }, options));
  group.dataset.productGroup = "";
  grid.append(group);
}

function setNutritionProductBasis(form, product) {
  if (!product.basis_amount) form.elements.basis_amount.value = "";
  if (product.basis_unit) return;
  form.elements.basis_unit.prepend(h("option", { value: "", selected: true, disabled: true }, "Bezugsmenge auswählen"));
  form.elements.basis_unit.value = "";
}

// A size counts in the basis unit; a product counted per portion takes none (#3452). Before a unit
// is chosen the sizes show with "g/ml", so a new product never hides them (#4440).
function syncNutritionProductSizes(form) {
  const unit = form.elements.basis_unit.value;
  for (const label of form.querySelectorAll("[data-product-size]")) {
    // A database food of unknown basis takes no size: its unit cannot be chosen (#4440).
    label.hidden = unit === "portion" || (form.dataset.database === "true" && !unit);
    // One text node: a label that is a grid would put the name, the unit and the bracket on three lines.
    const name = label.querySelector("[data-size-label]");
    name.textContent = `${name.dataset.sizeLabel} (${unit || "g/ml"})`;
  }
}

function setNutritionProductMetadata(form, product) {
  for (const key of ["source_url", "external_id"]) form.elements[key].value = nutritionProductValue(product[key]);
  const provenance = product.provenance && typeof product.provenance === "object" ? product.provenance : { kind: product.source || product.provenance || "packaging_label", requires_confirmation: true };
  form.elements.provenance.value = JSON.stringify(provenance);
  form.elements.warnings.value = JSON.stringify(product.warnings || []);
}

function setNutritionProductConfidence(form, product) {
  const confidence = Number(product.confidence);
  const warning = Number.isFinite(confidence) && confidence < 0.65 ? "Geringe Erkennungssicherheit. Werte besonders sorgfältig prüfen." : "Erkannte Werte bitte mit dem Etikett abgleichen.";
  const confidenceLine = form.querySelector("[data-extraction-confidence]");
  // Only values read from a photo carry a confidence; a manual product or an edit has none. 0 is a real, lowest reading (#3930).
  const extracted = product.confidence != null && product.confidence !== "" && Number.isFinite(confidence);
  confidenceLine.hidden = !extracted;
  confidenceLine.textContent = extracted ? `Erkennungssicherheit: ${Math.round(confidence * 100)} %. ${warning}` : "";
  const checklist = form.querySelector("[data-extraction-warnings]");
  const warnings = Array.isArray(product.warnings) ? product.warnings.map((text) => String(text ?? "").trim()).filter(Boolean) : [];
  checklist.replaceChildren(...warnings.map((text) => h("li", null, text)));
  checklist.hidden = warnings.length === 0;
  for (const [field, score] of Object.entries(product.field_confidence || {})) {
    const input = form.elements.namedItem(field);
    if (input && Number(score) < 0.65) { input.classList.add("nutrition-low-confidence"); input.title = "Unsichere Fotoerkennung; bitte am Etikett prüfen."; }
  }
}

// #5099: a value saved from a web page names it under its field, an http(s) link only, while the field holds that value.
// Only a stored product keeps its marks: a lookup hit (data_origin) saved as a new product does not.
function setNutritionProductSources(form, product) {
  if (!product.id || product.data_origin) return;
  for (const [key, mark] of Object.entries(product.filled_fields || {})) {
    const input = form.elements.namedItem(key);
    let url;
    try { url = new URL(String(mark?.source_url || "")); } catch { continue; }
    if (!input || !["manual", "web"].includes(mark.origin) || !["http:", "https:"].includes(url.protocol)) continue;
    const link = h("a", { className: "nutrition-field-source", href: url.href, target: "_blank", rel: "noopener noreferrer" }, `Web: ${url.hostname} ↗`);
    const filled = input.value;
    input.addEventListener("input", () => { link.hidden = input.value !== filled; });
    input.after(link);
  }
}

function nutritionProductPayload(form) {
  const data = Object.fromEntries(new FormData(form).entries());
  const numbers = Object.keys(NUTRITION_FIELD_NAMES);
  if (form.dataset.database === "true") return { id: data.id, ...Object.fromEntries(numbers.map((key) => [key, data[key] === "" ? null : Number(data[key])])), ...nutritionProductSizesPayload(data, form.elements.basis_unit.value) };
  const source = data.source || "packaging_label";
  let provenance;
  try { provenance = JSON.parse(data.provenance || "{}"); } catch { provenance = {}; }
  const payload = { ...data, source, provenance: { ...(provenance && typeof provenance === "object" ? provenance : {}), kind: source, confirmed: true } };
  try { payload.warnings = JSON.parse(data.warnings || "[]"); } catch { payload.warnings = []; }
  for (const key of [...numbers, "basis_amount", "confidence", "caffeine_mg"]) payload[key] = data[key] === "" ? null : Number(data[key]);
  payload.food_group = data.food_group || null;
  return { ...payload, ...nutritionProductSizesPayload(data, data.basis_unit) };
}

// A size counts in the basis unit; a disabled basis unit (a database food) is read from the field.
function nutritionProductSizesPayload(data, unit) {
  const payload = {};
  for (const size of ["portion", "package"]) {
    const amount = ["g", "ml"].includes(unit) && data[`${size}_amount`] ? Number(data[`${size}_amount`]) : null;
    payload[`${size}_amount`] = amount;
    payload[`${size}_unit`] = amount === null ? null : unit;
  }
  return payload;
}

const NUTRITION_FIELD_NAMES = { kcal: "Energie", carbs_g: "Kohlenhydrate", protein_g: "Eiweiß", fat_g: "Fett", sugar_g: "Zucker", fiber_g: "Ballaststoffe", salt_g: "Salz", saturated_fat_g: "Gesättigte Fettsäuren" };
const NUTRITION_PRODUCT_SECTIONS = [["favorites", "Favoriten"], ["all", "Alle Produkte"]];
// The food groups of backend/nutrition/food_groups.py (GROUPS) by their German names, as the product form and the
// cards show them; tests/nutrition-lookup-status.test.cjs keeps both lists equal (#4993).
const NUTRITION_FOOD_GROUPS = {
  vegetables: "Gemüse", fruit: "Obst", juice: "Saft", legumes: "Hülsenfrüchte", nuts_seeds: "Nüsse und Samen", plant_oil: "Pflanzenöl", plant_spread: "Pflanzliches Streichfett", butter: "Butter",
  whole_grain: "Vollkorn", grain: "Getreide", potatoes: "Kartoffeln", dairy: "Milch", fish: "Fisch", meat: "Fleisch", sausage: "Wurst", egg: "Ei",
};
// Both sections start collapsed whenever the page is opened (#2267).
const nutritionProductSectionsOpen = { favorites: false, all: false };

function nutritionIsDatabaseProduct(product) {
  return product.origin ? product.origin !== "own" : product.local === false;
}

function nutritionMissingFields(product) {
  // Saturated fat is on few labels: its gap never makes a product incomplete (#5045).
  const keys = Array.isArray(product.missing_fields) ? product.missing_fields : Object.keys(NUTRITION_FIELD_NAMES).filter((key) => key !== "saturated_fat_g" && product[key] == null);
  return keys.map((key) => NUTRITION_FIELD_NAMES[key] || key);
}

// A fetch time as the athlete's local date, "01.10.2026".
function nutritionProductDate(value) {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime()) ? date.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" }) : "";
}

const NUTRITION_SOURCE_NAMES = { packaging_label: "Verpackungsangabe", manual: "manuell", open_food_facts: "Open Food Facts", yazio: "Yazio", bls: "BLS", fddb_export: "FDDB" };

function nutritionOriginText(product) {
  if (!nutritionIsDatabaseProduct(product)) return ["eigen", NUTRITION_SOURCE_NAMES[product.source]].filter(Boolean).join(" · ");
  const date = nutritionProductDate(product.fetched_at || product.stored_at);
  return date ? `Datenbank · Stand ${date}` : "Datenbank";
}

function nutritionIncompleteMark(label, text) {
  const mark = h("span", { className: "nutrition-incomplete", "aria-label": label }, text);
  mark.setAttribute("role", "img");
  return mark;
}

const NUTRITION_AUDIT_FIELDS = { kcal: "Energie", carbs_g: "Kohlenhydrate", protein_g: "Protein", fat_g: "Fett", sugar_g: "Zucker", fiber_g: "Ballaststoffe", salt_g: "Salz", saturated_fat_g: "Gesättigte Fettsäuren" };

// The text of each finding of the read-only product audit (#4923); the server finds them, a fix stays an explicit edit.
function nutritionAuditTexts(product) {
  const amount = (field, value) => (field === "kcal" ? `${nutritionNumber(value)} kcal` : `${nutritionNumber(value, "g")} g`);
  const differing = (fields) => fields.map(({ field, stored, current }) => `${NUTRITION_AUDIT_FIELDS[field] || field} ${amount(field, current)} statt ${amount(field, stored)}`).join(", ");
  return (product.audit || []).map((finding) => {
    if (finding.kind === "kcal_mismatch") return `kcal passen nicht zu den Makros (${nutritionNumber(finding.stored)} statt ${nutritionNumber(finding.computed)} kcal)`;
    if (finding.kind === "off_drift") return `Open Food Facts nennt jetzt ${differing(finding.fields)}`;
    if (finding.kind === "uncertain_label") return `Etikett unsicher gelesen (${Math.round(finding.confidence * 100)} %), nie bearbeitet`;
    if (finding.kind === "duplicate") return `doppelt mit „${[finding.with.brand, finding.with.name].filter(Boolean).join(" · ")}“ (${finding.with.origin === "own" ? "eigen" : "Datenbank"})`;
    return "";
  }).filter(Boolean);
}

function reloadNutritionProducts(options = {}) {
  return loadNutritionProducts(document.querySelector("#nutritionProductQuery").value.trim(), options);
}

function showNutritionProductError(prefix, error) {
  document.querySelector("#nutritionProductStatus").textContent = `${prefix}: ${error.message}`;
}

async function refreshNutritionProduct(product, button) {
  setSaving(button, true);
  const status = document.querySelector("#nutritionProductStatus");
  const generation = state.sessionGeneration;
  try {
    // A product without an EAN is re-checked by its BLS name; the server refuses one without (#5099).
    const result = await api("/api/nutrition/products/database/refresh", { method: "POST", body: JSON.stringify({ id: product.id }) });
    if (generation !== state.sessionGeneration) return;
    await reloadNutritionProducts({ refresh: true });
    if (generation !== state.sessionGeneration) return;
    // #5093: the past meals given its saturated fat share the receipt's undo.
    showNutritionReceipt(status, [`„${product.name}“ aktualisiert.`, nutritionSaturatedFilled(result.saturated_filled), result.notice || result.food?.notice].filter(Boolean).join(" "), [result.change, result.saturated_change], () => reloadNutritionProducts({ refresh: true }));
  } catch (error) {
    if (generation !== state.sessionGeneration) return;
    status.textContent = error.reason === "nutrition_product_barcode_missing"
      ? "Keine EAN und kein eindeutiger BLS-Name. EAN unter Bearbeiten eintragen."
      : `Eintrag konnte nicht aktualisiert werden: ${error.message}`;
  }
  setSaving(button, false);
}

// #3299: one background run re-checks every product with the single "Aktualisieren" rule; the
// button shows its progress and the end its counts.
// "Aufräumen" (#3444): the server names the products not used for the chosen days;
// the athlete sees the number and the list first, then one run removes them, with one undo.
let nutritionCleanupSequence = 0;

async function openNutritionCleanup() {
  document.querySelector("#nutritionCleanupDays").value = "90";
  document.querySelector("#nutritionCleanupDialog").showModal();
  await loadNutritionCleanup();
}

async function loadNutritionCleanup() {
  const sequence = ++nutritionCleanupSequence;
  const days = document.querySelector("#nutritionCleanupDays").value;
  const count = document.querySelector("#nutritionCleanupCount");
  const list = document.querySelector("#nutritionCleanupList");
  const confirm = document.querySelector("#nutritionCleanupConfirm");
  const status = document.querySelector("#nutritionCleanupStatus");
  setSaving(confirm, false); confirm.disabled = true; status.textContent = ""; count.textContent = "Wird gezählt…";
  try {
    const preview = await api(`/api/nutrition/products/cleanup?days=${encodeURIComponent(days)}`);
    if (sequence !== nutritionCleanupSequence) return;
    const today = todayIso();
    const noun = preview.count === 1 ? "Produkt wird" : "Produkte werden";
    count.textContent = preview.count ? `${preview.count} ${noun} gelöscht.` : "Nichts zu löschen.";
    list.hidden = !preview.count;
    list.querySelector("ul").replaceChildren(...preview.products.map((product) => h("li", null,
      [product.brand, product.name].filter(Boolean).join(" · "), " ",
      h("small", null, nutritionLastUseText({ ...product, usage_count: product.last_used ? 1 : 0 }, today)))));
    confirm.textContent = `${preview.count} löschen`;
    confirm.disabled = !preview.count;
  } catch (error) {
    if (sequence === nutritionCleanupSequence) { count.textContent = ""; status.textContent = `Konnte nicht gezählt werden: ${error.message}`; }
  }
}

async function runNutritionCleanup() {
  const confirm = document.querySelector("#nutritionCleanupConfirm");
  const days = Number(document.querySelector("#nutritionCleanupDays").value);
  setSaving(confirm, true);
  try {
    const result = await api("/api/nutrition/products/cleanup", { method: "POST", body: JSON.stringify({ days, confirmed: true }) });
    document.querySelector("#nutritionCleanupDialog").close();
    await reloadNutritionProducts();
    showNutritionReceipt(document.querySelector("#nutritionProductStatus"), `${result.count} ${result.count === 1 ? "Produkt" : "Produkte"} gelöscht.`, result.change, () => reloadNutritionProducts());
  } catch (error) {
    document.querySelector("#nutritionCleanupStatus").textContent = error.message;
    setSaving(confirm, false);
  }
}

// "Frühere Einträge korrigieren?" (#4926): after a product's values changed, the meals that used it hold the
// old ones, which bends the 12-week windows. The server names the meals and the change; nothing is
// preselected, "Nur das Produkt" keeps the past as it is, and one confirmed run corrects the meals with one undo.
const NUTRITION_REPRICE_MACROS = [["carbs_g", "Kohlenhydrate"], ["protein_g", "Protein"], ["fat_g", "Fett"]];
const NUTRITION_REPRICE_LISTED = 3;
let nutritionRepriceProductId = null;

function nutritionRepriceSigned(value) {
  return `${value < 0 ? "−" : "+"}${AppFormat.number(Math.abs(value), { digits: 1 })}`;
}

function nutritionRepriceText({ product, count, days, totals }) {
  const changes = NUTRITION_REPRICE_MACROS.filter(([key]) => totals[key]).map(([key, label]) => `${label} ${nutritionRepriceSigned(totals[key])} g`);
  if (totals.kcal) changes.unshift(`${nutritionRepriceSigned(totals.kcal)} kcal`);
  const entries = count === 1 ? "1 früheren Eintrag" : `${count} früheren Einträgen`;
  const dayText = days === 1 ? "1 Tag" : `${days} Tagen`;
  const where = `${entries} an ${dayText}`;
  const effect = changes.length ? `Mit den neuen Werten: ${changes.join(", ")}.` : "Mit den neuen Werten ändern sich Zucker, Ballaststoffe, Salz oder gesättigte Fettsäuren.";
  return `${product.name} steckt in ${where}. ${effect}`;
}

function nutritionRepriceLines(entries) {
  const whole = (kcal) => AppFormat.number(Math.round(kcal), { digits: 0 });
  const lines = entries.slice(0, NUTRITION_REPRICE_LISTED).map((entry) => {
    const day = `${entry.meal_date.slice(8, 10)}.${entry.meal_date.slice(5, 7)}.`;
    return `${day} · ${NUTRITION_STORED_MEAL_LABELS[entry.meal_type] || "Mahlzeit"} · ${whole(entry.kcal_before)} → ${whole(entry.kcal_after)} kcal`;
  });
  if (entries.length > NUTRITION_REPRICE_LISTED) lines.push(`… ${entries.length - NUTRITION_REPRICE_LISTED} weitere`);
  return lines;
}

function showNutritionReprice(preview) {
  nutritionRepriceProductId = preview.product.id;
  document.querySelector("#nutritionRepriceText").textContent = nutritionRepriceText(preview);
  const list = document.querySelector("#nutritionRepriceList");
  list.open = false;
  list.querySelector("ul").replaceChildren(...nutritionRepriceLines(preview.entries).map((line) => h("li", null, line)));
  const confirm = document.querySelector("#nutritionRepriceConfirm");
  // The busy state of an earlier run first: it restores the label it saved.
  setSaving(confirm, false);
  confirm.textContent = `${preview.count} ${preview.count === 1 ? "Eintrag" : "Einträge"} korrigieren`;
  document.querySelector("#nutritionRepriceStatus").textContent = "";
  document.querySelector("#nutritionRepriceDialog").showModal();
}

// Asked only after a saved edit that changed the values; the product is saved either way, so a failed
// preview simply offers nothing.
async function offerNutritionReprice(productId) {
  const generation = state.sessionGeneration;
  try {
    const preview = await api(`/api/nutrition/products/reprice?id=${encodeURIComponent(productId)}`);
    if (generation === state.sessionGeneration && preview.count > 0) showNutritionReprice(preview);
  } catch {
    // Nothing past changes without the athlete's answer.
  }
}

async function runNutritionReprice() {
  const confirm = document.querySelector("#nutritionRepriceConfirm");
  const generation = state.sessionGeneration;
  setSaving(confirm, true);
  try {
    const result = await api("/api/nutrition/products/reprice", { method: "POST", body: JSON.stringify({ id: nutritionRepriceProductId, confirmed: true }) });
    if (generation !== state.sessionGeneration) return;
    document.querySelector("#nutritionRepriceDialog").close();
    resetEnergy();
    showNutritionReceipt(document.querySelector("#nutritionProductStatus"), `${result.count} ${result.count === 1 ? "Eintrag" : "Einträge"} korrigiert.`, result.change, () => { resetEnergy(); return reloadNutritionProducts(); });
  } catch (error) {
    if (generation !== state.sessionGeneration) return;
    document.querySelector("#nutritionRepriceStatus").textContent = error.message;
    setSaving(confirm, false);
  }
}

let nutritionRefreshAllTimer = null;

function nutritionSaturatedFilled(count, end = ".") {
  if (!count || count <= 0) return "";
  return `Gesättigte Fettsäuren in ${count} ${count === 1 ? "früheren Eintrag" : "früheren Einträgen"} ergänzt${end}`;
}

function nutritionRefreshAllReceipt(run) {
  const verb = run.drifting === 1 ? "weicht" : "weichen";
  const drifting = run.drifting > 0 ? ` · ${run.drifting} ${verb} von Open Food Facts ab` : "";
  const saturated = run.saturated_filled > 0 ? ` · ${nutritionSaturatedFilled(run.saturated_filled, "")}` : "";
  const counts = `${run.filled} ergänzt, ${run.unchanged} unverändert, ${run.skipped} ohne EAN übersprungen, ${run.failed} fehlgeschlagen${drifting}${saturated}`;
  // #3475: a run stops after repeated Open Food Facts timeouts; the rest keeps its values.
  if (run.stopped === "food_database_timeout") return `Open Food Facts antwortet gerade nicht. Angehalten nach ${run.done} / ${run.total}: ${counts}. Die übrigen Produkte bleiben unverändert.`;
  return `Alle aktualisiert: ${counts}.`;
}

async function showNutritionRefreshAll(run, announce) {
  const button = document.querySelector("#nutritionRefreshAllButton");
  clearTimeout(nutritionRefreshAllTimer);
  button.disabled = Boolean(run?.running);
  button.textContent = run?.running ? `Aktualisiere ${run.done} / ${run.total}` : "Alle aktualisieren";
  if (run?.running) {
    nutritionRefreshAllTimer = setTimeout(() => void pollNutritionRefreshAll(true), 1500);
  } else if (announce && run?.finished_at) {
    const generation = state.sessionGeneration;
    await reloadNutritionProducts({ refresh: true });
    if (generation === state.sessionGeneration) document.querySelector("#nutritionProductStatus").textContent = nutritionRefreshAllReceipt(run);
  }
}

async function pollNutritionRefreshAll(announce = false, start = false) {
  const generation = state.sessionGeneration;
  try {
    const run = await api("/api/nutrition/products/refresh-all", start ? { method: "POST", body: "{}" } : undefined);
    if (generation === state.sessionGeneration) await showNutritionRefreshAll(run, announce);
  } catch (error) {
    if (generation !== state.sessionGeneration) return;
    await showNutritionRefreshAll(null, false);
    showNutritionProductError("Aktualisieren", error);
  }
}

async function deleteNutritionProduct(product) {
  const database = nutritionIsDatabaseProduct(product);
  // Only the irreversible removal from the database asks; an own product acts at once with its undo line.
  if (database && !await requestConfirmation(`Der Eintrag „${product.name}“ wird aus der Datenbank entfernt. Eigene Produkte bleiben erhalten.`, { title: "Datenbankeintrag entfernen?", danger: true, confirmLabel: "Entfernen" })) return;
  const generation = state.sessionGeneration;
  try {
    const result = await api(database ? "/api/nutrition/products/database/delete" : "/api/nutrition/products/archive", { method: "POST", body: JSON.stringify({ id: product.id, confirmed: true }) });
    if (generation !== state.sessionGeneration) return;
    await reloadNutritionProducts();
    if (generation !== state.sessionGeneration) return;
    showNutritionReceipt(document.querySelector("#nutritionProductStatus"), database ? `Eintrag „${product.name}“ aus der Datenbank entfernt.` : `Produkt „${product.name}“ gelöscht.`, result.change, () => reloadNutritionProducts());
  } catch (error) { if (generation === state.sessionGeneration) showNutritionProductError(database ? "Eintrag konnte nicht entfernt werden" : "Produkt konnte nicht gelöscht werden", error); }
}

// Edit and delete are the pencil and the trash icon of the card, the other actions words (#4279).
function nutritionProductActionButton(kind, label, product) {
  if (kind === "edit") return messageActionButton("edit", `Produkt bearbeiten: ${product.name}`);
  if (kind === "trash") return messageActionButton("trash", `Produkt löschen: ${product.name}`);
  return h("button", { type: "button", className: kind === "primary" ? "push-button" : "secondary-button" }, label);
}

function appendNutritionProductActions(card, product, local) {
  if (!local || product.local === false) {
    const button = h("button", { type: "button", className: "push-button" }, "Lokal speichern");
    button.addEventListener("click", () => saveNutritionProduct(product)); card.append(button);
  } else if (product.id) {
    const actions = h("div", "nutrition-actions");
    for (const [label, kind, run] of [
      ["Verwenden", "primary", () => useNutritionProduct(product)],
      ["Bearbeiten", "edit", () => saveNutritionProduct(product)],
      ["Aktualisieren", "plain", (button) => refreshNutritionProduct(product, button)],
      ["Löschen", "trash", () => deleteNutritionProduct(product)],
    ]) {
      const button = nutritionProductActionButton(kind, label, product);
      button.addEventListener("click", async () => {
        if (kind !== "trash") { run(button); return; }
        // One tap, one delete: the button waits for the request, as the removed dialog did.
        setSaving(button, true, "");
        try { await run(button); } finally { setSaving(button, false); }
      });
      actions.append(button);
      // Without a known unit an amount cannot be counted against the values.
      if (label === "Verwenden" && !product.basis_unit) { button.disabled = true; button.title = "Bezugsmenge unbekannt"; }
    }
    card.append(actions);
  }
}

// The star ("favorite") and the ⊘ ("not_suggest", #4993) of a product or saved meal card: a toggle that shows its
// state, writes through `write(next)` and hands a failure to `fail`. It redraws in place, so a search hit's star
// stays where it is after the write stored the food.
function nutritionFlagButton(flag, item, write, fail) {
  const star = flag === "favorite";
  let on = Boolean(item[flag]);
  const button = h("button", { type: "button", className: star ? "nutrition-favorite" : "nutrition-favorite nutrition-not-suggest" });
  const draw = () => {
    let label = `Nicht vorschlagen: ${item.name}`;
    let glyph = "⊘";
    if (star) {
      label = `${on ? "Favorit entfernen" : "Als Favorit markieren"}: ${item.name}`;
      glyph = on ? "★" : "☆";
    }
    button.setAttribute("aria-pressed", String(on));
    button.setAttribute("aria-label", label);
    button.textContent = glyph;
  };
  draw();
  button.addEventListener("click", async () => {
    setSaving(button, true, "");
    try {
      await write(!on);
      on = !on;
    } catch (error) {
      fail(error);
    }
    setSaving(button, false);
    draw();
  });
  return button;
}

// A stored product's star; a search hit that is not stored yet passes its database id, which the server stores first.
function nutritionFavoriteButton(product, id = product.id) {
  return nutritionFlagButton("favorite", product, async (favorite) => {
    await api("/api/nutrition/products/favorite", { method: "POST", body: JSON.stringify({ id, favorite }) });
    await reloadNutritionProducts({ refresh: true });
  }, (error) => showNutritionProductError("Favorit konnte nicht geändert werden", error));
}

function nutritionNotSuggestButton(product) {
  return nutritionFlagButton("not_suggest", product, async (value) => {
    const { change } = await api("/api/nutrition/products/not-suggest", { method: "POST", body: JSON.stringify({ id: product.id, not_suggest: value }) });
    const reload = () => reloadNutritionProducts({ refresh: true });
    await reload();
    showNutritionReceipt(document.querySelector("#nutritionProductStatus"), `„${product.name}“ wird ${value ? "nicht " : "wieder "}vorgeschlagen.`, change, reload);
  }, (error) => showNutritionProductError("Markierung konnte nicht geändert werden", error));
}

// The chips of a card: the food group by its German name, "nicht vorschlagen" while set (#4993).
function nutritionGroupChip(group) {
  const label = NUTRITION_FOOD_GROUPS[group];
  if (!label) return null;
  const chip = createStatusChip(label);
  chip.classList.add("grp-chip");
  return chip;
}

function nutritionNotSuggestChip(item) {
  if (!item.not_suggest) return null;
  const chip = createStatusChip("nicht vorschlagen");
  chip.classList.add("warning", "nosug-chip");
  return chip;
}

function nutritionProductSection(key, title, products, searching) {
  const section = h("details", { className: "nutrition-product-section", dataset: { section: key } });
  // A new search opens the sections with hits once; later toggles are kept.
  if (searching) nutritionProductSectionsOpen[key] = products.length > 0;
  section.open = nutritionProductSectionsOpen[key];
  // A replaced section's late toggle must not overwrite the shown one's state (#3735).
  section.addEventListener("toggle", () => { if (section.isConnected !== false) nutritionProductSectionsOpen[key] = section.open; });
  const incomplete = products.filter((product) => nutritionMissingFields(product).length).length;
  const audited = products.filter((product) => product.audit?.length).length;
  section.append(
    h("summary", null, `${title} (${products.length})`, incomplete ? [" ", nutritionIncompleteMark(`${incomplete} unvollständig`, `⚠ ${incomplete} unvollständig`)] : null, audited ? [" ", nutritionIncompleteMark(`${audited} prüfen`, `⚠ ${audited} prüfen`)] : null),
    h("div", "nutrition-list", products.map((product) => nutritionProductCard(product, true))));
  return section;
}

// How many logged meals used the product (#3435) and when it was last used (#3444),
// from the merged list's read.
function nutritionUsageCount(product) {
  if (!Number.isInteger(product.usage_count)) return null;
  const count = product.usage_count;
  return h("span", { className: `nutrition-usage${count ? "" : " is-zero"}` }, `${count}-mal erfasst`);
}

// "14.11." for a day of this year, "14.11.2025" for an older one.
function nutritionShortDay(day, today) {
  const [year, month, date] = String(day).slice(0, 10).split("-");
  return `${date}.${month}.${year === today.slice(0, 4) ? "" : year}`;
}

function nutritionLastUseText(product, day = null) {
  if (!Number.isInteger(product.usage_count)) return "";
  const today = day || todayIso();
  if (product.last_used) return product.last_used === today ? "zuletzt heute" : `zuletzt ${nutritionShortDay(product.last_used, today)}`;
  const created = product.created_at ? timezoneDateKey(state.data?.profile?.timezone, new Date(product.created_at)) : "";
  return created ? `nie genutzt · angelegt ${nutritionShortDay(created, today)}` : "nie genutzt";
}

// A stored product: star and ⊘. A search hit that is not stored yet: the star only, by its database id (#4993).
function nutritionProductMarkButtons(product, local) {
  if (local && product.id && product.local !== false) return [nutritionFavoriteButton(product), nutritionNotSuggestButton(product)];
  const hit = [product.id, product.external_id].find((id) => NUTRITION_FOOD_ID.test(String(id)));
  return !local && hit ? [nutritionFavoriteButton(product, hit)] : [];
}

function nutritionProductCard(product, local) {
  const kcalLabel = product.kcal == null ? "kcal unbekannt" : `${product.kcal} kcal`;
  const missing = nutritionMissingFields(product);
  const card = h("article", "nutrition-card nutrition-product-card",
    h("div", "nutrition-product-head",
      h("h3", null, [product.brand, product.name].filter(Boolean).join(" · ") || "Unbenanntes Produkt"),
      nutritionUsageCount(product),
      ...nutritionProductMarkButtons(product, local)),
    h("p", null, `${kcalLabel} · Kohlenhydrate ${nutritionNumber(product.carbs_g, "g")} g · Protein ${nutritionNumber(product.protein_g, "g")} g · Fett ${nutritionNumber(product.fat_g, "g")} g`),
    h("div", "nutrition-product-marks",
      nutritionNotSuggestChip(product),
      nutritionGroupChip(product.group),
      h("span", "nutrition-origin", nutritionOriginText(product)),
      nutritionLastUseText(product) ? h("span", "nutrition-last-use", nutritionLastUseText(product)) : null,
      missing.length ? nutritionIncompleteMark(`Unvollständig, es fehlen: ${missing.join(", ")}`, `⚠ fehlt: ${missing.join(", ")}`) : null,
      nutritionAuditTexts(product).map((text) => nutritionIncompleteMark(`Prüfen: ${text}`, `⚠ prüfen: ${text}`))),
    h("small", null, [product.barcode ? `EAN ${product.barcode}` : "", product.basis_amount && product.basis_unit ? `Basis: ${product.basis_amount} ${product.basis_unit}` : "Bezugsmenge unbekannt", ...nutritionProductSizes(product).map(({ label, amount, unit }) => `${label} ${nutritionNumber(amount)} ${unit}`)].filter(Boolean).join(" · ")));
  appendNutritionProductActions(card, product, local);
  return card;
}

// "Online suchen" under a search of this list (#4992, #4951): the databases are asked only by the tap, for the term
// shown, never per keystroke. Each hit is a card of its source with "Lokal speichern", the product form.
let nutritionOnlineQuery = "";

function clearNutritionOnlineSearch() {
  nutritionOnlineQuery = "";
  const target = document.querySelector("#nutritionOnlineSearch");
  if (target) { target.hidden = true; target.replaceChildren(); }
}

// A hit of a database as a product card; a BLS food has no id the product table knows, so it is saved as a new one.
function nutritionOnlineCard(food) {
  const prefix = NUTRITION_FOOD_ID.exec(String(food.id))?.[1];
  const product = normalizeNutritionProduct(food);
  if (prefix === "bls") { Object.assign(product, { source: "bls", external_id: food.id }); delete product.id; }
  const card = nutritionProductCard(product, false);
  card.querySelector(".nutrition-origin").textContent = NUTRITION_FOOD_ORIGINS[prefix] || "Datenbank";
  return card;
}

function renderNutritionOnlineSearch(search) {
  const target = document.querySelector("#nutritionOnlineSearch");
  const term = search.trim();
  if (!target) return;
  if (term.length < 2) { clearNutritionOnlineSearch(); return; }
  // A background read of the same search keeps the answer shown.
  if (nutritionOnlineQuery === term && !target.hidden) return;
  nutritionOnlineQuery = term;
  const ask = h("button", { type: "button", className: "secondary-button" }, "Online suchen");
  const status = h("output", { className: "tab-sync-detail", "aria-live": "polite" });
  const found = h("div", "nutrition-list");
  target.replaceChildren(h("div", "nutrition-actions", ask), status, found);
  target.hidden = false;
  ask.addEventListener("click", async () => {
    const generation = state.sessionGeneration;
    const current = () => generation === state.sessionGeneration && nutritionOnlineQuery === term;
    setSaving(ask, true, "Suche läuft …");
    status.textContent = "";
    try {
      const { foods, notes } = await nutritionOnlineLookup(term);
      if (!current()) return;
      status.textContent = [foods.length ? "" : "Keine Treffer.", ...notes].filter(Boolean).join(" ");
      found.replaceChildren(...(foods.length ? [h("h3", null, `Online-Datenbanken (${foods.length})`), ...foods.map(nutritionOnlineCard)] : []));
    } catch (error) {
      if (current() && !isSessionEndedError(error)) status.textContent = `Online-Suche fehlgeschlagen: ${error.message}`;
    } finally {
      setSaving(ask, false);
    }
  });
}

let nutritionProductSearchShown = "";
// What was open before a search; clearing the search restores it.
let nutritionProductSectionsBeforeSearch = null;

// Without any product the refresh and clean-up buttons have nothing to act on, and the status line says "Keine
// Produkte gefunden." once, so the list stays empty (#3936 G-13).
function showNutritionProductActions(targetId, products, search) {
  if (targetId === "#nutritionProducts") document.querySelector("#nutritionProductActions")?.toggleAttribute("hidden", !products?.length && !search);
}

function noNutritionProductsText(targetId) {
  return targetId === "#nutritionProducts" ? "" : "Keine Produkte gefunden.";
}

function renderNutritionProducts(products, { local = true, targetId = "#nutritionProducts", search = "" } = {}) {
  const target = document.querySelector(targetId);
  if (!target) return;
  // A section opened just before this render keeps its state even before its toggle event ran (#3735).
  if (targetId === "#nutritionProducts") {
    for (const node of target.children) if (Object.hasOwn(nutritionProductSectionsOpen, node.dataset?.section ?? "")) nutritionProductSectionsOpen[node.dataset.section] = node.open;
  }
  target.replaceChildren();
  showNutritionProductActions(targetId, products, search);
  if (!products?.length) { target.textContent = noNutritionProductsText(targetId); return; }
  const items = products.map(normalizeNutritionProduct);
  if (!local || targetId !== "#nutritionProducts") { target.append(...items.map((product) => nutritionProductCard(product, local))); return; }
  const newSearch = Boolean(search) && search !== nutritionProductSearchShown;
  if (newSearch && !nutritionProductSearchShown) nutritionProductSectionsBeforeSearch = { ...nutritionProductSectionsOpen };
  if (!search && nutritionProductSectionsBeforeSearch) { Object.assign(nutritionProductSectionsOpen, nutritionProductSectionsBeforeSearch); nutritionProductSectionsBeforeSearch = null; }
  nutritionProductSearchShown = search || "";
  target.append(...NUTRITION_PRODUCT_SECTIONS.map(([key, title]) => nutritionProductSection(key, title, items.filter((product) => Boolean(product.favorite) === (key === "favorites")), newSearch)));
}

// The queued meal the open dialog replaces (an edit from the outbox, #3817), else null.
let nutritionOutboxEdit = null;

// A rejected queued meal opens in the product dialog with its product and amount.
async function editQueuedMeal(edit) {
  try {
    const { products } = await api("/api/nutrition/products?scope=all");
    const product = products.map(normalizeNutritionProduct).find((item) => item.id === edit.payload.product_id);
    if (!product) throw new Error("Das Produkt ist nicht mehr vorhanden.");
    await useNutritionProduct(product, edit);
  } catch (error) {
    toast(`Eintrag nicht bearbeitbar: ${error.message}`, true);
  }
}

async function useNutritionProduct(product, edit = null) {
  const unit = nutritionProductUnit(product);
  nutritionProductForUse = product;
  nutritionOutboxEdit = edit;
  const useSequence = ++nutritionProductUseSequence;
  const dialog = document.querySelector("#nutritionProductUseDialog");
  document.querySelector("#nutritionProductUseName").textContent = product.name || "Lokales Produkt";
  document.querySelector("#nutritionProductUseUnit").textContent = `(in ${unit})`;
  const amount = document.querySelector("#nutritionProductUseAmount");
  amount.value = renderNutritionProductUseSizes(product, unit) ?? (product.basis_amount || 100);
  const select = document.querySelector("#nutritionProductUseMeal");
  const addButton = document.querySelector("#nutritionProductUseAdd");
  const status = document.querySelector("#nutritionProductUseStatus");
  // A save still running from an earlier open keeps no spinner on the reopened dialog (#4268).
  setSaving(addButton, false);
  select.replaceChildren(...NUTRITION_NEW_MEALS.map(([type, label]) => h("option", { value: type ? `new:${type}` : "", selected: !type }, label))); status.textContent = "";
  // A queued meal keeps its stored type: no choice of a new or an existing meal.
  select.closest("label").hidden = Boolean(edit);
  // A new meal of today takes the time now, one of another day none (the server's type default); a queued meal keeps its stored one.
  const diaryDay = document.querySelector("#nutritionDate").value || todayIso();
  const now = diaryDay === todayIso() ? nutritionClockNow() : "";
  document.querySelector("#nutritionProductUseTime").value = edit ? edit.payload.meal_time || "" : now;
  syncNutritionProductUseTime();
  if (edit) {
    amount.value = edit.payload.amount;
    for (const chip of document.querySelectorAll("#nutritionProductUseSizes input")) chip.checked = Number(chip.value) === Number(amount.value);
    dialog.showModal();
    return;
  }
  // The button never waits for the meals below: the default, a new snack, needs no read (#4450).
  dialog.showModal();
  const generation = state.sessionGeneration;
  try {
    const day = await api(`/api/nutrition/day?date=${encodeURIComponent(document.querySelector("#nutritionDate").value || todayIso())}`);
    if (generation !== state.sessionGeneration || useSequence !== nutritionProductUseSequence) return;
    for (const meal of day.entries || []) {
      select.append(h("option", { value: meal.id }, [nutritionMealTitle(meal), String(meal.description || "").slice(0, 40)].filter(Boolean).join(" · ")));
    }
  } catch (error) {
    if (generation === state.sessionGeneration && useSequence === nutritionProductUseSequence) status.textContent = `Mahlzeiten konnten nicht geladen werden: ${error.message}`;
  }
}

// The stored portion and package of a product, in its basis unit (#3452).
function nutritionProductSizes(product = {}) {
  return [["portion", "Portion"], ["package", "Packung"]]
    .filter(([size]) => Number(product[`${size}_amount`]) > 0 && product[`${size}_unit`] === product.basis_unit)
    .map(([size, label]) => ({ size, label, amount: Number(product[`${size}_amount`]), unit: product[`${size}_unit`] }));
}

// Chips for 1 Portion, ½ Packung and 1 Packung; returns the portion to start with.
function renderNutritionProductUseSizes(product, unit) {
  const field = document.querySelector("#nutritionProductUseSizes");
  const group = field.querySelector(".chip-group");
  const choices = nutritionProductSizes(product).flatMap(({ size, amount }) => size === "portion"
    ? [["1 Portion", amount]]
    : [["½ Packung", amount / 2], ["1 Packung", amount]])
    // A chip shows its amount to one decimal.
    .map(([text, value]) => [text, Math.round(value * 10) / 10]);
  const portion = choices.find(([text]) => text === "1 Portion")?.[1];
  group.replaceChildren(...choices.map(([text, value]) => h("label", "chip",
    h("input", { type: "radio", name: "nutritionProductUseSize", value: String(value), checked: text === "1 Portion" }),
    h("span", null, `${text} · ${nutritionNumber(value)} ${unit}`))));
  field.hidden = choices.length === 0;
  return portion;
}

function selectNutritionProductUseSize(event) {
  const amount = document.querySelector("#nutritionProductUseAmount");
  if (event.target.name === "nutritionProductUseSize") { amount.value = event.target.value; return; }
  // A typed amount keeps a chip only while it is that chip's amount.
  for (const chip of document.querySelectorAll("#nutritionProductUseSizes input")) chip.checked = Number(chip.value) === Number(amount.value) && chip.checked;
}

function nutritionProductUnit(product = {}) {
  const unit = String(product.basis_unit || "g").toLowerCase();
  return ["g", "ml", "portion"].includes(unit) ? unit : "g";
}

function nutritionProductUseAmount() {
  const product = nutritionProductForUse;
  const form = document.querySelector("#nutritionProductUseForm");
  if (!product || !form.reportValidity()) return null;
  return { product, unit: nutritionProductUnit(product), amount: document.querySelector("#nutritionProductUseAmount").value };
}

function closeNutritionProductUse() {
  document.querySelector("#nutritionProductUseDialog")?.close();
  nutritionProductForUse = null;
}

// A snack of today that waits in the outbox keeps the time it was entered, not the later
// time it is sent (review on #3761); the fixed meals take the server's type default (#4271).
function queuedMealPayload(body) {
  if (body.meal_time || body.meal_date !== todayIso() || (body.meal_type && body.meal_type !== "snack")) return body;
  return { ...body, meal_time: nutritionClockNow() };
}

// The time of day now, HH:MM in the profile's time zone.
function nutritionClockNow() {
  return new Intl.DateTimeFormat("de-DE", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: state.data?.profile?.timezone || undefined }).format(new Date());
}

// The time belongs to a new meal: adding to an existing meal keeps that meal's time.
function syncNutritionProductUseTime() {
  const choice = document.querySelector("#nutritionProductUseMeal").value;
  document.querySelector("#nutritionProductUseTime").closest("label").hidden = Boolean(choice) && !choice.startsWith("new:");
}

// The new meals the product dialog offers: the fixed meals and the snack, the default (#4271).
const NUTRITION_NEW_MEALS = [["breakfast", "Neues Frühstück"], ["lunch", "Neues Mittagessen"], ["dinner", "Neues Abendessen"], ["", "Neuer Snack"]];

// The existing meal to extend, or the type of the new meal: a queued entry keeps its stored type.
function nutritionProductUseChoice(edit) {
  const choice = edit ? "" : document.querySelector("#nutritionProductUseMeal").value;
  return { mealId: choice.startsWith("new:") ? "" : choice, mealType: edit?.payload.meal_type || choice.replace("new:", "") || "snack" };
}

// The edited queued entry is gone: the next save is a new meal of its type, the choice set to it (#4298).
function nutritionOutboxEntryGone(mealType) {
  nutritionOutboxEdit = null;
  document.querySelector("#nutritionProductUseMeal").value = mealType === "snack" ? "" : `new:${mealType}`;
}

async function addNutritionProductToMeal() {
  const use = nutritionProductUseAmount();
  const edit = nutritionOutboxEdit;
  const { mealId, mealType } = nutritionProductUseChoice(edit);
  const mealLabel = NUTRITION_MEAL_LABELS[mealType] || "Mahlzeit";
  if (!use) return;
  const generation = state.sessionGeneration;
  const addButton = document.querySelector("#nutritionProductUseAdd");
  setSaving(addButton, true);
  try {
    const time = document.querySelector("#nutritionProductUseTime").value;
    const body = mealId
      ? { id: mealId, product_id: use.product.id, amount: Number(use.amount), unit: use.unit }
      : { product_id: use.product.id, amount: Number(use.amount), unit: use.unit, meal_type: mealType, meal_date: edit?.payload.meal_date || document.querySelector("#nutritionDate").value || todayIso(), ...(time && { meal_time: time }), source: "manual" };
    // An emptied time leaves a snack of today the time it was entered.
    const queued = queuedMealPayload(body);
    // A new meal waits in the outbox when the server cannot be reached; adding to a meal does not.
    const result = mealId
      ? await api("/api/nutrition/entry/add-product", { method: "POST", body: JSON.stringify(body) })
      : await saveOwnEntry({ kind: "meal", method: "POST", path: "/api/nutrition/entry", payload: body, queuedPayload: queued, label: `„${use.product.name}“ als ${mealLabel}`, replaces: edit });
    if (generation !== state.sessionGeneration) return;
    closeNutritionProductUse();
    if (result.outboxEntry) {
      document.querySelector("#nutritionProductStatus").textContent = `„${use.product.name}“ wartet, noch nicht gesendet.`;
      return;
    }
    // The receipt comes with the write's answer; the list then reads the new use count (#3435)
    // without waiting for it: that read scans the whole diary (#4269).
    const reload = () => { void reloadNutritionProducts({ keepStatus: true }); };
    showNutritionReceipt(document.querySelector("#nutritionProductStatus"), `„${use.product.name}“ ${mealId ? "zur Mahlzeit ergänzt" : "als " + mealLabel + " erfasst"}.`, result.change, reload);
    reload();
  } catch (error) {
    if (generation !== state.sessionGeneration) return;
    // The queued entry is gone meanwhile: the next save goes out as a new meal of the stored type, the choice
    // set to it (Gitar on #3830, #4298).
    if (error?.reason === "outbox_entry_gone") nutritionOutboxEntryGone(mealType);
    document.querySelector("#nutritionProductUseStatus").textContent = `Produkt konnte nicht erfasst werden: ${error.message}`;
    setSaving(addButton, false);
  }
}

function isCurrentNutritionProductLoad(sequence, generation, expectedQuery) {
  return sequence === nutritionProductLoadSequence
    && generation === state.sessionGeneration
    && (expectedQuery === null || document.querySelector("#nutritionProductQuery").value.trim() === expectedQuery);
}

function prepareNutritionProductLookup(preserveLookup) {
  if (preserveLookup) return;
  nutritionLookupResultShown = false;
  const lookup = document.querySelector("#nutritionLookupResult");
  if (lookup) { lookup.hidden = true; lookup.replaceChildren(); }
}

function showNutritionProductLoadError(preserveLookup, sequence, generation, expectedQuery, error) {
  if (!preserveLookup && isCurrentNutritionProductLoad(sequence, generation, expectedQuery)) {
    document.querySelector("#nutritionProductStatus").textContent = `Produktsuche fehlgeschlagen: ${error.message}`;
  }
}

// keepStatus leaves the status line to a receipt shown before the list reads again (#4269).
async function loadNutritionProducts(query = "", { background = false, throwOnError = false, refresh = false, expectedQuery = null, keepStatus = false } = {}) {
  if (background && nutritionLookupResultShown && !refresh) return;
  const preserveLookup = refresh && nutritionLookupResultShown;
  prepareNutritionProductLookup(preserveLookup);
  const sequence = ++nutritionProductLoadSequence;
  const generation = state.sessionGeneration;
  const status = document.querySelector("#nutritionProductStatus");
  // A background load never takes the status line from a lookup or a receipt.
  const quiet = preserveLookup || keepStatus || background;
  // A quiet load still ends a searching message an overtaken load left behind, with its
  // list or its error (Gitar on #4301).
  const searching = "Produkte werden gesucht …";
  if (!quiet) status.textContent = searching;
  try {
    const search = query ? "&q=" + encodeURIComponent(query) : "";
    // Only this list asks for the product audit (#4923); the prefetch and the queued-meal edit read plain.
    const result = await api(`/api/nutrition/products?scope=all&audit=1${search}`);
    if (!isCurrentNutritionProductLoad(sequence, generation, expectedQuery)) return;
    renderNutritionProducts(result.products || [], { search: query });
    if (!quiet || status.textContent === searching) status.textContent = result.products?.length ? "" : "Keine Produkte gefunden.";
    renderNutritionOnlineSearch(query);
  } catch (error) {
    showNutritionProductLoadError(quiet && status.textContent !== searching, sequence, generation, expectedQuery, error);
    if (throwOnError) throw error;
  }
}

async function submitNutritionProductForm(form) {
  const generation = state.sessionGeneration;
  const editor = document.querySelector("#nutritionExtraction");
  const status = document.querySelector("#nutritionProductStatus");
  const submit = form.querySelector('button[type="submit"]');
  setSaving(submit, true);
  try {
    const payload = nutritionProductPayload(form);
    const saved = await api("/api/nutrition/products", { method: payload.id ? "PUT" : "POST", body: JSON.stringify({ ...payload, confirmed: true }) });
    if (generation !== state.sessionGeneration) return;
    // The list is read again with the search the athlete is in.
    editor.hidden = true; editor.replaceChildren();
    // The saved hit is an own product now: the search offers "Online suchen" afresh.
    clearNutritionOnlineSearch();
    await reloadNutritionProducts();
    const name = saved.product?.name || "Produkt";
    const message = form.dataset.database === "true" ? `Nährwerte von „${name}“ gespeichert.` : `Produkt „${name}“ lokal gespeichert.`;
    if (generation !== state.sessionGeneration) return;
    showNutritionReceipt(status, message, saved.change, () => reloadNutritionProducts());
    // A new product is selected for a meal at once, no search needed (#3435).
    if (!payload.id && saved.product?.id && saved.product.basis_unit) void useNutritionProduct(normalizeNutritionProduct(saved.product));
    // An edit that changed the values may correct the past meals too (#4926).
    if (payload.id && saved.product?.id && nutritionProductValues(form) !== form.dataset.values) void offerNutritionReprice(saved.product.id);
  } catch (error) {
    if (generation === state.sessionGeneration) status.textContent = `Produkt konnte nicht gespeichert werden: ${error.message}`;
  } finally {
    setSaving(submit, false);
  }
}

async function saveNutritionProduct(product) {
  if (product instanceof HTMLFormElement) return submitNutritionProductForm(product);
  const editor = document.querySelector("#nutritionExtraction");
  const form = nutritionProductForm(normalizeNutritionProduct(product));
  editor.replaceChildren(); editor.append(form); editor.hidden = false;
  form.scrollIntoView({ block: "nearest" });
  form.addEventListener("submit", (event) => { event.preventDefault(); void saveNutritionProduct(form); });
  form.querySelector("[data-product-cancel]").addEventListener("click", () => { editor.hidden = true; editor.replaceChildren(); });
}

async function lookupNutritionProduct(barcode) {
  const generation = state.sessionGeneration;
  const clean = String(barcode || "").replace(/\D/g, "");
  if (!/^\d{8,14}$/.test(clean)) { document.querySelector("#nutritionBarcodeStatus").textContent = "Bitte eine gültige EAN mit 8 bis 14 Ziffern eingeben."; return; }
  try {
    document.querySelector("#nutritionBarcodeStatus").textContent = "Produkt wird gesucht …";
    const result = await api("/api/nutrition/products/lookup", { method: "POST", body: JSON.stringify({ barcode: clean }) });
    if (generation !== state.sessionGeneration) return;
    document.querySelector("#nutritionBarcodeDialog")?.close();
    ++nutritionProductLoadSequence;
    nutritionLookupResultShown = true;
    const product = result.product || result.foods?.[0] || result.products?.[0] || null;
    const isLocal = result.local !== false && result.source !== "open_food_facts";
    const editor = document.querySelector("#nutritionExtraction");
    if (editor) { editor.replaceChildren(); editor.hidden = true; }
    const lookup = document.querySelector("#nutritionLookupResult");
    if (lookup) lookup.hidden = false;
    renderNutritionProducts(product ? [{ ...product, local: isLocal }] : [], { local: isLocal, targetId: "#nutritionLookupResult" });
    document.querySelector("#nutritionProductStatus").textContent = isLocal ? "Lokales Produkt gefunden." : "Online-Treffer gefunden. Prüfe ihn und speichere ihn lokal.";
    if (product && !isLocal) await saveNutritionProduct(normalizeNutritionProduct({ ...product, barcode: product.barcode || clean, source: result.source || product.source || "open_food_facts" }));
  } catch (error) { if (generation === state.sessionGeneration) document.querySelector("#nutritionBarcodeStatus").textContent = `Produktsuche fehlgeschlagen: ${error.message}`; }
}

function stopNutritionBarcode() {
  nutritionBarcodeSession += 1;
  if (nutritionBarcodeFrame) cancelAnimationFrame(nutritionBarcodeFrame);
  nutritionBarcodeFrame = null;
  nutritionBarcodeStream?.getTracks().forEach((track) => track.stop());
  nutritionBarcodeStream = null;
  const video = document.querySelector("#nutritionBarcodeVideo");
  if (video) { video.srcObject = null; video.hidden = true; }
}

async function scanNutritionBarcode() {
  const dialog = document.querySelector("#nutritionBarcodeDialog");
  const video = document.querySelector("#nutritionBarcodeVideo");
  const status = document.querySelector("#nutritionBarcodeStatus");
  dialog.showModal();
  const session = ++nutritionBarcodeSession;
  const generation = state.sessionGeneration;
  if (!("BarcodeDetector" in globalThis) || !navigator.mediaDevices?.getUserMedia) { status.textContent = "Automatisches Scannen wird hier nicht unterstützt. Gib die EAN manuell ein."; return; }
  try {
    nutritionBarcodeDetector = new BarcodeDetector({ formats: ["ean_13", "ean_8", "upc_a", "upc_e"] });
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false });
    if (session !== nutritionBarcodeSession || !dialog.open || generation !== state.sessionGeneration) { stream.getTracks().forEach((track) => track.stop()); return; }
    nutritionBarcodeStream = stream;
    // The picture shows only while a camera delivers one; unsupported scanning leaves no black box (#4037).
    video.srcObject = nutritionBarcodeStream; video.hidden = false; await video.play(); status.textContent = "Barcode vor die Kamera halten …";
    const scan = async () => {
      if (!dialog.open || session !== nutritionBarcodeSession || generation !== state.sessionGeneration) return;
      try { const codes = await nutritionBarcodeDetector.detect(video); if (codes[0]?.rawValue) { document.querySelector("#nutritionBarcodeManual").value = codes[0].rawValue; await lookupNutritionProduct(codes[0].rawValue); return; } } catch (_) { /* continue until cancelled */ }
      if (session !== nutritionBarcodeSession || generation !== state.sessionGeneration) return;
      nutritionBarcodeFrame = requestAnimationFrame(scan);
    };
    nutritionBarcodeFrame = requestAnimationFrame(scan);
  } catch (error) { if (session === nutritionBarcodeSession && generation === state.sessionGeneration) { status.textContent = `Kamera nicht verfügbar. Gib die EAN manuell ein. (${error.message})`; stopNutritionBarcode(); } }
}

document.querySelector("#nutritionProductSearch")?.addEventListener("submit", (event) => { event.preventDefault(); void loadNutritionProducts(document.querySelector("#nutritionProductQuery").value.trim()); });
document.querySelector("#nutritionRefreshAllButton")?.addEventListener("click", () => void pollNutritionRefreshAll(true, true));
document.querySelector("#nutritionCleanupButton")?.addEventListener("click", () => void openNutritionCleanup());
document.querySelector("#nutritionCleanupDays")?.addEventListener("change", () => void loadNutritionCleanup());
document.querySelector("#nutritionCleanupCancel")?.addEventListener("click", () => document.querySelector("#nutritionCleanupDialog").close());
document.querySelector("#nutritionCleanupForm")?.addEventListener("submit", (event) => { event.preventDefault(); void runNutritionCleanup(); });
document.querySelector("#nutritionRepriceForm")?.addEventListener("submit", (event) => { event.preventDefault(); void runNutritionReprice(); });
document.querySelector("#nutritionRepriceSkip")?.addEventListener("click", () => document.querySelector("#nutritionRepriceDialog").close());
document.querySelector("#nutritionProductManual")?.addEventListener("click", () => saveNutritionProduct({ source: "manual", basis_amount: 100, basis_unit: "g" }));
document.querySelector("#nutritionBarcodeButton")?.addEventListener("click", () => void scanNutritionBarcode());
document.querySelector("#nutritionBarcodeCancel")?.addEventListener("click", () => document.querySelector("#nutritionBarcodeDialog")?.close());
document.querySelector("#nutritionBarcodeDialog")?.addEventListener("close", stopNutritionBarcode);
document.querySelector("#nutritionBarcodeForm")?.addEventListener("submit", (event) => { event.preventDefault(); void lookupNutritionProduct(document.querySelector("#nutritionBarcodeManual").value); });
document.querySelector("#nutritionProductUseCancel")?.addEventListener("click", () => document.querySelector("#nutritionProductUseDialog")?.close());
document.querySelector("#nutritionProductUseDialog")?.addEventListener("close", () => { nutritionProductForUse = null; nutritionOutboxEdit = null; ++nutritionProductUseSequence; });
document.querySelector("#nutritionProductUseForm")?.addEventListener("submit", (event) => { event.preventDefault(); void addNutritionProductToMeal(); });
document.querySelector("#nutritionProductUseForm")?.addEventListener("input", selectNutritionProductUseSize);
document.querySelector("#nutritionProductUseMeal")?.addEventListener("change", syncNutritionProductUseTime);
function handleNutritionRoute(route) {
  if (route === "nutrition/products") return;
  nutritionProductSectionsOpen.favorites = nutritionProductSectionsOpen.all = false;
  // The kept sections close too, so the next render does not read them back as open (#3735).
  for (const node of document.querySelector("#nutritionProducts")?.children || []) if (node.dataset?.section) node.open = false;
  nutritionProductSearchShown = "";
  nutritionProductSectionsBeforeSearch = null;
  clearNutritionOnlineSearch();
  const query = document.querySelector("#nutritionProductQuery"); if (query) query.value = "";
  stopNutritionBarcode(); document.querySelector("#nutritionBarcodeDialog")?.close();
}
globalThis.AppNutrition = Object.freeze({ handleRoute: handleNutritionRoute });
globalThis.addEventListener("pagehide", stopNutritionBarcode);
document.addEventListener("visibilitychange", () => { if (document.hidden) stopNutritionBarcode(); });
