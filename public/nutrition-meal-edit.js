// A diary meal's components: remove, change the amount, swap for another food (#3948) or add one (#4270), and its day,
// type and time (#3985).
// The server recalculates; the dialog sends only the index and the change, never nutrient values.
let nutritionMealEdit = null;

const NUTRITION_MEAL_UNITS = new Set(["g", "ml", "portion"]);
// The times a main meal takes when it has no named one, as the server applies them.
const NUTRITION_DEFAULT_TIMES = { breakfast: "09:00", lunch: "12:00", dinner: "18:00" };
const NUTRITION_FOOD_ID = /^(bls|off|yazio):/;
const NUTRITION_FOOD_ORIGINS = { bls: "BLS 4.0", off: "Open Food Facts", yazio: "Yazio" };

function nutritionMealEditNodes() {
  const root = document.querySelector("#nutritionMealEditDialog");
  const pick = (id) => root.querySelector(`#nutritionMealEdit${id}`);
  return { root, form: pick("Main"), main: pick("Main"), swap: pick("Swap"), date: pick("Date"), time: pick("Time"), type: pick("Type"), unknown: pick("Unknown"), title: pick("Title"), subtitle: pick("Subtitle"), list: pick("List"), save: pick("Save"), status: pick("Status"), query: pick("Query"), results: pick("Results"), swapStatus: pick("SwapStatus"), add: pick("Add"), estimate: pick("Estimate"), keep: pick("Keep") };
}

// "BLS 4.0", "Open Food Facts", "Yazio", "Eigenes Produkt" or "Schätzung" for a stored component.
function nutritionComponentOrigin(component) {
  const basis = component.nutrition_basis || {};
  if (basis.kind === "database") return NUTRITION_FOOD_ORIGINS[NUTRITION_FOOD_ID.exec(String(basis.food?.id))?.[1]] || "Datenbank";
  if (basis.kind === "local_product") return nutritionDatabaseLabel(basis.product) || "Eigenes Produkt";
  return component.kind === "estimate" ? "Schätzung" : "Eingegeben";
}

async function openNutritionMealEdit(item) {
  const status = document.querySelector("#nutritionStatus");
  try {
    const { components, revision } = await api(`/api/nutrition/entry/components?id=${encodeURIComponent(item.id)}`);
    const known = item.logged_time_known !== false;
    const time = known ? String(item.logged_at).split("T")[1]?.slice(0, 5) || "" : "";
    nutritionMealEdit = {
      item,
      meal: { date: item.meal_date, time, type: item.meal_type, unknown: !known, original: { date: item.meal_date, time, type: item.meal_type, unknown: !known } },
      revision,
      generation: state.sessionGeneration,
      rows: components.map((component) => ({ index: component.index, name: component.name, unit: component.unit, originalUnit: component.unit, original: String(component.amount), amount: String(component.amount), kcal: component.kcal, origin: nutritionComponentOrigin(component), removed: false, swap: null })),
      swapRow: null,
      searchSequence: 0,
    };
  } catch (error) {
    status.textContent = `Mahlzeit konnte nicht geöffnet werden: ${error.message}`;
    return;
  }
  const nodes = nutritionMealEditNodes();
  nodes.subtitle.textContent = [nutritionMealTitle(item), item.description].filter(Boolean).join(" · ");
  nodes.status.textContent = "";
  nodes.estimate.textContent = item.estimate_uncertain ? "Markierung entfernen" : "Als geschätzt markieren";
  // A save still running from an earlier open keeps no spinner on the reopened dialog (#4268).
  setSaving(nodes.save, false);
  // A stored type no new entry gets stays selectable for its own meal.
  nodes.type.replaceChildren(...Object.entries(NUTRITION_STORED_MEAL_LABELS)
    .filter(([value]) => value in NUTRITION_MEAL_LABELS || value === item.meal_type)
    .map(([value, label]) => h("option", { value }, label)));
  renderNutritionMealEdit();
  showAccessibleDialog(nodes.root);
}

function nutritionMealEditChanges() {
  const edits = [];
  for (const row of nutritionMealEdit.rows) {
    // An added food is stored with the other edits on "Speichern" (#4270).
    if (row.added) { edits.push({ add: { [row.added.key]: row.added.id, amount: Number(row.amount), unit: row.unit } }); continue; }
    const resized = row.amount !== row.original || row.unit !== row.originalUnit;
    // A food in another unit than the estimate's portion names its unit with the amount.
    const sized = { ...(resized ? { amount: Number(row.amount) } : {}), ...(row.unit === row.originalUnit ? {} : { unit: row.unit }) };
    if (row.removed) edits.push({ index: row.index, remove: true });
    else if (row.swap) edits.push({ index: row.index, [row.swap.key]: row.swap.id, ...sized });
    else if (resized) edits.push({ index: row.index, ...sized });
  }
  return edits;
}

// The meal's own fields that differ from the stored ones, as the server takes them; null when none do.
function nutritionMealFieldChanges() {
  const { date, time, type, unknown, original } = nutritionMealEdit.meal;
  const changes = { ...(date === original.date ? {} : { meal_date: date }), ...(type === original.type ? {} : { meal_type: type }) };
  if (unknown) { if (!original.unknown) changes.logged_time_known = false; }
  // A new type names the shown time too, so the saved time is the one the athlete saw.
  else if (original.unknown || time !== original.time || type !== original.type) changes.meal_time = time;
  return Object.keys(changes).length ? changes : null;
}

function renderNutritionMealFields() {
  const nodes = nutritionMealEditNodes();
  const { date, time, type, unknown } = nutritionMealEdit.meal;
  Object.assign(nodes.date, { value: date });
  Object.assign(nodes.type, { value: type });
  Object.assign(nodes.time, { value: unknown ? "" : time, disabled: unknown });
  nodes.unknown.checked = unknown;
}

function changeNutritionMealField(event) {
  if (!nutritionMealEdit) return;
  const nodes = nutritionMealEditNodes();
  const meal = nutritionMealEdit.meal;
  if (event.target === nodes.type) {
    // A default time follows the new type; a time the athlete named stays.
    if (!meal.unknown && meal.time === NUTRITION_DEFAULT_TIMES[meal.type] && NUTRITION_DEFAULT_TIMES[nodes.type.value]) meal.time = NUTRITION_DEFAULT_TIMES[nodes.type.value];
    meal.type = nodes.type.value;
  }
  if (event.target === nodes.date) meal.date = nodes.date.value;
  if (event.target === nodes.time) meal.time = nodes.time.value;
  if (event.target === nodes.unknown) meal.unknown = nodes.unknown.checked;
  renderNutritionMealFields();
  updateNutritionMealEditSave();
}

function renderNutritionMealEdit() {
  const nodes = nutritionMealEditNodes();
  const { rows, swapRow } = nutritionMealEdit;
  nodes.main.hidden = Boolean(swapRow);
  nodes.subtitle.hidden = Boolean(swapRow);
  nodes.swap.hidden = !swapRow;
  if (swapRow) {
    nodes.title.textContent = swapRow.adding ? "Zutat hinzufügen" : `Tauschen: ${swapRow.name}`;
    return;
  }
  nodes.title.textContent = "Mahlzeit bearbeiten";
  renderNutritionMealFields();
  nodes.list.replaceChildren(...rows.map(nutritionMealEditRow));
  // A meal holds at most 20 components, as the server checks.
  nodes.add.disabled = rows.filter((row) => !row.removed).length >= 20;
  updateNutritionMealEditSave();
}

function updateNutritionMealEditSave() {
  const nodes = nutritionMealEditNodes();
  const offline = !navigator.onLine;
  // A running save keeps its button locked (#4268), and the two rare actions wait for it.
  const busy = nodes.save.getAttribute("aria-busy") === "true";
  const dirty = nutritionMealEditChanges().length > 0 || Boolean(nutritionMealFieldChanges());
  for (const button of [nodes.estimate, nodes.keep]) {
    button.disabled = busy || offline || dirty;
    button.title = dirty ? "Erst speichern" : "";
  }
  if (busy) return;
  nodes.save.disabled = offline || !dirty;
  if (offline) nodes.status.textContent = "Offline: Speichern erst mit Verbindung möglich.";
  else if (nodes.status.textContent.startsWith("Offline")) nodes.status.textContent = "";
}

function nutritionMealEditRow(row) {
  const shown = row.swap ? row.swap.name : row.name;
  // The stored kcal fits only the stored amount.
  const detail = () => {
    if (row.added) return row.origin;
    if (row.swap) return `${row.swap.origin} · statt ${row.name}`;
    return [row.origin, row.amount === row.original && row.kcal != null ? `${nutritionNumber(row.kcal)} kcal` : ""].filter(Boolean).join(" · ");
  };
  const small = h("small", null, detail());
  const head = h("div", null, h("strong", null, shown), h("br"), small);
  const item = h("li", { className: `edit-row${row.removed ? " is-removed" : ""}` }, head);
  if (row.removed) {
    const restore = h("button", { type: "button", className: "secondary-button" }, "Wiederherstellen");
    restore.addEventListener("click", () => { row.removed = false; renderNutritionMealEdit(); });
    item.append(h("div", "edit-controls", h("span", null, "Wird entfernt"), h("div", "push", restore)));
    return item;
  }
  const amount = h("input", { type: "number", value: row.amount, min: "0", max: "10000", step: "any", required: true, inputMode: "decimal", "aria-label": `Menge ${shown}` });
  amount.addEventListener("input", () => { row.amount = amount.value; small.textContent = detail(); updateNutritionMealEditSave(); });
  const swap = row.added ? null : h("button", { type: "button", className: "secondary-button", "aria-label": `${shown} tauschen` }, "Tauschen");
  swap?.addEventListener("click", () => openNutritionMealSwap(row));
  const remove = messageActionButton("trash", `${shown} entfernen`);
  // An added row is not stored yet: its removal drops it.
  remove.addEventListener("click", () => {
    if (row.added) nutritionMealEdit.rows.splice(nutritionMealEdit.rows.indexOf(row), 1);
    else row.removed = true;
    renderNutritionMealEdit();
  });
  item.append(h("div", "edit-controls", h("label", "edit-amount", amount, h("span", null, row.unit)), h("div", "push", swap, remove)));
  return item;
}

function openNutritionMealSwap(row) {
  const nodes = nutritionMealEditNodes();
  nutritionMealEdit.swapRow = row;
  nodes.query.value = "";
  nodes.results.replaceChildren();
  nodes.swapStatus.textContent = "";
  renderNutritionMealEdit();
  nodes.query.focus();
}

function closeNutritionMealSwap() {
  nutritionMealEdit.swapRow = null;
  nutritionMealEdit.searchSequence += 1;
  renderNutritionMealEdit();
}

// The result lists of a food search (#4951): "Deine Produkte" with the own hits and "Online suchen" below.
// The databases are asked only by that tap, for the term shown, never per keystroke or after a miss; their
// hits follow as "Online-Datenbanken", each labelled by its source. `keep` drops the foods the caller
// cannot use, `entry` draws one hit, `current` tells whether the search is still the one shown.

// One tap on "Online suchen": the databases for the term. A rejected login or app version has its own hint;
// the other failing sources are named as "nicht erreichbar".
async function nutritionOnlineLookup(query) {
  const { foods = [], failed_sources: failed = [], failed_reasons: reasons = {}, hints = [] } = await api("/api/nutrition/products/lookup", { method: "POST", body: JSON.stringify({ query, online: true }) });
  const lost = failed.filter((source) => !["food_database_auth_failed", "food_database_version_blocked"].includes(reasons[source])).map((source) => NUTRITION_SOURCE_NAMES[source] || source);
  return { foods, notes: [lost.length ? `${lost.join(", ")} nicht erreichbar.` : "", ...hints].filter(Boolean) };
}

function nutritionSearchSections({ results, status, query, own, keep, entry, current = () => true, empty = "Keine Treffer." }) {
  const ask = h("button", { type: "button", className: "secondary-button" }, "Online suchen");
  const online = h("div", "swap-sections");
  results.replaceChildren(h("h3", null, "Deine Produkte"), h("ul", "swap-results", keep(own).map(entry)), ask, online);
  ask.addEventListener("click", async () => {
    setSaving(ask, true, "Suche läuft …");
    status.textContent = "";
    try {
      const { foods, notes } = await nutritionOnlineLookup(query);
      if (!current()) return;
      const found = keep(foods);
      status.textContent = [found.length ? "" : empty, ...notes].filter(Boolean).join(" ");
      online.replaceChildren(h("h3", null, "Online-Datenbanken"), h("ul", "swap-results", found.map(entry)));
    } catch (error) {
      if (current() && !isSessionEndedError(error)) status.textContent = `Online-Suche fehlgeschlagen: ${error.message}`;
    } finally {
      setSaving(ask, false);
    }
  });
}

async function searchNutritionMealSwap() {
  const nodes = nutritionMealEditNodes();
  const { swapRow: row, generation } = nutritionMealEdit;
  const sequence = ++nutritionMealEdit.searchSequence;
  const query = nodes.query.value.trim();
  if (query.length < 2) { nodes.swapStatus.textContent = "Mindestens 2 Zeichen."; return; }
  nodes.swapStatus.textContent = "Suche läuft …";
  nodes.results.replaceChildren();
  try {
    const { foods = [] } = await api("/api/nutrition/products/lookup", { method: "POST", body: JSON.stringify({ query }) });
    const current = () => generation === state.sessionGeneration && sequence === nutritionMealEdit?.searchSequence;
    if (!current()) return;
    // A food counted in another unit cannot take the amount (no density conversion); only an
    // estimate in portions has no weight to keep, so its swap asks for the amount. An added
    // food asks for its amount in its own unit.
    const keep = (found) => found.map((food) => ({ ...normalizeNutritionProduct(food), id: food.id })).filter((food) => food.id && NUTRITION_MEAL_UNITS.has(food.basis_unit) && (row.adding || food.basis_unit === row.unit || row.originalUnit === "portion"));
    const inUnit = row.adding || row.originalUnit === "portion" ? "" : ` in ${row.unit}`;
    nodes.swapStatus.textContent = "";
    nutritionSearchSections({ results: nodes.results, status: nodes.swapStatus, query, own: foods, keep, entry: (food) => nutritionMealSwapResult(row, food), current, empty: `Keine Treffer${inUnit}.` });
  } catch (error) {
    if (sequence === nutritionMealEdit?.searchSequence) nodes.swapStatus.textContent = `Suche fehlgeschlagen: ${error.message}`;
  }
}

function nutritionMealSwapResult(row, food) {
  const prefix = NUTRITION_FOOD_ID.exec(String(food.id))?.[1];
  const origin = prefix ? NUTRITION_FOOD_ORIGINS[prefix] : nutritionDatabaseLabel(food) || "Eigenes Produkt";
  const name = [food.brand, food.name].filter(Boolean).join(" · ");
  const facts = `pro ${nutritionNumber(food.basis_amount ?? 100)} ${food.basis_unit} · ${nutritionNumber(food.kcal)} kcal · Kohlenhydrate ${nutritionNumber(food.carbs_g)} g · Protein ${nutritionNumber(food.protein_g)} g · Fett ${nutritionNumber(food.fat_g)} g`;
  const button = h("button", { type: "button", className: "swap-result" }, h("strong", null, name), h("span", "origin", origin), h("small", null, facts));
  button.addEventListener("click", () => {
    if (row.adding) {
      nutritionMealEdit.rows.push({ added: { key: prefix ? "food_id" : "product_id", id: food.id }, name, origin, unit: food.basis_unit, originalUnit: food.basis_unit, amount: "", original: "", removed: false, swap: null });
      closeNutritionMealSwap();
      nutritionMealEditNodes().list.lastElementChild?.querySelector("input")?.focus();
      return;
    }
    row.swap = { key: prefix ? "food_id" : "product_id", id: food.id, name, origin };
    if (food.basis_unit !== row.unit) { row.unit = food.basis_unit; row.amount = ""; }
    closeNutritionMealSwap();
  });
  return h("li", null, button);
}

async function saveNutritionMealEdit() {
  const nodes = nutritionMealEditNodes();
  const edit = nutritionMealEdit;
  const { item, rows, revision, generation } = edit;
  if (!nodes.form.reportValidity()) return;
  // Without a component the meal goes: "Speichern" is no delete cue, so this path asks first.
  if (rows.every((row) => row.removed && !row.added)) {
    const confirmed = await requestConfirmation(`Die Mahlzeit „${item.description}“ wird gelöscht, weil keine Zutat übrig ist.`, { title: "Mahlzeit löschen?", danger: true, confirmLabel: "Löschen" });
    if (confirmed && await deleteNutritionEntry(item)) nodes.root.close();
    return;
  }
  setSaving(nodes.save, true);
  nodes.status.textContent = "";
  let result;
  const edits = nutritionMealEditChanges();
  const meal = nutritionMealFieldChanges();
  try {
    result = await api("/api/nutrition/entry/components", { method: "POST", body: JSON.stringify({ id: item.id, revision, ...(edits.length ? { edits } : {}), ...(meal ? { meal } : {}) }) });
  } catch (error) {
    setSaving(nodes.save, false);
    if (generation !== state.sessionGeneration) return;
    const message = `Mahlzeit konnte nicht gespeichert werden: ${error.message}`;
    // The dialog was closed while the request ran: a toast carries the error.
    if (!nodes.root.open || nutritionMealEdit !== edit) { toast(message, true); return; }
    nodes.status.textContent = message;
    updateNutritionMealEditSave();
    return;
  }
  setSaving(nodes.save, false);
  if (generation !== state.sessionGeneration) return;
  nodes.root.close();
  // The change is saved; a failed reload still shows its receipt, and the diary reads again on the next refresh.
  const reload = () => { resetEnergy(); return loadNutrition({ preserve: true }); };
  await reload().catch(() => {});
  showNutritionReceipt(document.querySelector("#nutritionStatus"), "Mahlzeit geändert.", result.change, reload);
}

document.querySelector(".nutrition-meal-edit .edit-meal")?.addEventListener("input", changeNutritionMealField);
document.querySelector("#nutritionMealEditCancel")?.addEventListener("click", () => document.querySelector("#nutritionMealEditDialog").close());
document.querySelector("#nutritionMealEditBack")?.addEventListener("click", closeNutritionMealSwap);
// The two rare actions of a meal (#4305) act on the opened meal; the dialog closes and the diary shows the receipt.
function nutritionMealEditThen(action) {
  const item = nutritionMealEdit?.item;
  if (!item) return;
  document.querySelector("#nutritionMealEditDialog").close();
  void action(item);
}
document.querySelector("#nutritionMealEditEstimate")?.addEventListener("click", () => nutritionMealEditThen(markNutritionEstimate));
document.querySelector("#nutritionMealEditKeep")?.addEventListener("click", () => nutritionMealEditThen(openNutritionTemplateFromEntry));
// "+ Zutat" (#4279: "+ {Objekt}") opens the swap's search for a new component (#4270).
document.querySelector("#nutritionMealEditAdd")?.addEventListener("click", () => openNutritionMealSwap({ adding: true }));
document.querySelector("#nutritionMealEditMain")?.addEventListener("submit", (event) => { event.preventDefault(); void saveNutritionMealEdit(); });
document.querySelector("#nutritionMealEditSearch")?.addEventListener("submit", (event) => { event.preventDefault(); void searchNutritionMealSwap(); });
document.querySelector("#nutritionMealEditDialog")?.addEventListener("close", () => { nutritionMealEdit = null; });
for (const type of ["online", "offline"]) globalThis.addEventListener(type, () => { if (nutritionMealEdit && !nutritionMealEdit.swapRow) updateNutritionMealEditSave(); });
