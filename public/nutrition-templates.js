// Saved meals and composed meals (#3952): the list under Produkte, "Eintragen", "Bearbeiten", "Löschen",
// "Als Mahlzeit speichern" on a diary card and "Mahlzeit zusammenstellen". The server calculates every
// value; the client sends names, amounts and ids only. Each change shows its receipt with "Rückgängig".
let nutritionTemplates = [];
let nutritionTemplatesOpen = false;
let nutritionTemplateReads = 0;

// The products tab hides the diary's status line and has its own.
const nutritionTemplateStatus = () => document.querySelector(state.route === "nutrition/products" ? "#nutritionProductStatus" : "#nutritionStatus");
// The day the diary shows: new entries land there.
const nutritionSelectedDay = () => document.querySelector("#nutritionDate").value || todayIso();

async function loadNutritionTemplates() {
  const host = document.querySelector("#nutritionTemplates");
  if (!host) return;
  const read = ++nutritionTemplateReads;
  try {
    const { templates = [] } = await api("/api/nutrition/templates");
    // A newer read replaces this one.
    if (read !== nutritionTemplateReads) return;
    nutritionTemplates = templates;
  } catch (error) {
    if (read === nutritionTemplateReads && !isSessionEndedError(error)) host.replaceChildren(h("p", "tab-sync-detail", `Gespeicherte Mahlzeiten konnten nicht geladen werden: ${error.message}`));
    return;
  }
  renderNutritionTemplates();
}

function renderNutritionTemplates() {
  const host = document.querySelector("#nutritionTemplates");
  if (!host) return;
  const section = h("details", { className: "nutrition-product-section", open: nutritionTemplatesOpen },
    h("summary", null, `Gespeicherte Mahlzeiten (${nutritionTemplates.length})`),
    h("div", "nutrition-list", nutritionTemplates.map(nutritionTemplateCard)),
    h("button", { type: "button", className: "secondary-button", dataset: { nutritionCompose: "" } }, "Mahlzeit zusammenstellen"));
  section.addEventListener("toggle", () => { if (section.isConnected !== false) nutritionTemplatesOpen = section.open; });
  section.querySelector("[data-nutrition-compose]").addEventListener("click", () => openNutritionCompose());
  host.replaceChildren(section);
}

function nutritionTemplateCard(template) {
  const log = h("button", { type: "button" }, "Eintragen");
  log.addEventListener("click", () => openNutritionTemplateLog(template));
  const edit = messageActionButton("edit", `Gespeicherte Mahlzeit bearbeiten: ${template.name}`);
  edit.addEventListener("click", () => openNutritionTemplateEdit(template));
  const remove = messageActionButton("trash", `Gespeicherte Mahlzeit löschen: ${template.name}`);
  remove.addEventListener("click", () => void deleteNutritionTemplate(template, remove));
  const lines = template.cooked_weight_g
    ? nutritionPotLines(template)
    : [`${nutritionNumber(template.kcal)} kcal · KH ${nutritionNumber(template.carbs_g, "g")} g · Protein ${nutritionNumber(template.protein_g, "g")} g · Fett ${nutritionNumber(template.fat_g, "g")} g`];
  return h("article", { className: "nutrition-card", dataset: { templateId: template.id } },
    h("div", "nutrition-product-head", h("h3", null, template.name), nutritionTemplateFlagButton(template, "favorite"), nutritionTemplateFlagButton(template, "not_suggest")),
    template.not_suggest ? h("div", "nutrition-product-marks", nutritionNotSuggestChip(template)) : null,
    ...lines.map((line) => h("p", null, line)),
    h("div", "nutrition-template-actions", log, edit, remove));
}

// The star and the ⊘ of a saved meal (#4993): one write, then the list and the diary read again and the receipt
// names it with "Rückgängig".
function nutritionTemplateFlagButton(template, flag) {
  const star = flag === "favorite";
  return nutritionFlagButton(flag, template, async (value) => {
    const { change } = await api(`/api/nutrition/templates/${star ? "favorite" : "not-suggest"}`, { method: "POST", body: JSON.stringify({ id: template.id, value }) });
    const done = { favorite: ["ist kein Favorit mehr", "ist Favorit"], not_suggest: ["wird wieder vorgeschlagen", "wird nicht vorgeschlagen"] }[flag][Number(value)];
    await nutritionTemplateChanged(`„${template.name}“ ${done}.`, change);
  }, (error) => { if (!isSessionEndedError(error)) toast(error.message, true); });
}

// A batch meal (#4916) stores the whole pot's values with its cooked weight: the card names both and
// the values per 100 g of the cooked pot.
function nutritionPotLines(template) {
  const per100 = (value) => (value == null ? null : (Number(value) * 100) / template.cooked_weight_g);
  return [
    `Topf · ${nutritionNumber(template.cooked_weight_g)} g gekocht · ${nutritionNumber(template.kcal)} kcal`,
    `pro 100 g: ${nutritionNumber(per100(template.kcal))} kcal · KH ${nutritionNumber(per100(template.carbs_g))} g · Protein ${nutritionNumber(per100(template.protein_g))} g · Fett ${nutritionNumber(per100(template.fat_g))} g`,
  ];
}

// After a change: the list and the diary read again, the receipt names what happened.
async function nutritionTemplateChanged(message, change, result) {
  // The line of the tab the change was made on, whatever tab shows when the reads end.
  const status = nutritionTemplateStatus();
  const reload = async () => { await loadNutritionTemplates(); resetEnergy(); await loadNutrition({ preserve: true }); };
  await reload().catch(() => {});
  showNutritionReceipt(status, message, change, reload);
}

// One small dialog: a title, fields, and the buttons of the action; the dialog removes itself on close.
function nutritionTemplateDialog(title, fields, ...buttons) {
  const cancel = h("button", { type: "button", className: "secondary-button" }, "Abbrechen");
  const status = h("output", { className: "tab-sync-detail", "aria-live": "polite" });
  const form = h("form", { className: "confirmation-dialog nutrition-template-form" }, h("h2", { id: "nutritionTemplateDialogTitle" }, title), status, ...fields, h("div", "dialog-actions", cancel, ...buttons));
  const dialog = h("dialog", { id: "nutritionTemplateDialog", "aria-labelledby": "nutritionTemplateDialogTitle" }, form);
  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { restoreDialogFocus(dialog); dialog.remove(); });
  document.querySelector("#nutritionTemplateDialog")?.remove();
  document.body.append(dialog);
  return { dialog, form, status };
}

const nutritionMealTypeSelect = (value = "") => h("select", { name: "meal_type" }, [h("option", { value: "" }, "Automatisch"), ...Object.entries(NUTRITION_MEAL_LABELS).map(([key, label]) => h("option", { value: key, selected: key === value }, label))]);

// What the form shows as the day, time and type of a logged meal; empty fields are left out.
function nutritionTemplateMealFields(form) {
  const field = (name) => form.elements[name].value.trim();
  return Object.fromEntries([["meal_date", field("meal_date")], ["meal_time", field("meal_time")], ["meal_type", field("meal_type")]].filter(([, value]) => value));
}

const nutritionTemplateDayFields = (date = todayIso(), type = "") => [
  h("label", null, "Tag", h("input", { name: "meal_date", type: "date", required: true, value: date })),
  h("label", null, "Uhrzeit", h("input", { name: "meal_time", type: "time" })),
  h("label", null, "Mahlzeit", nutritionMealTypeSelect(type)),
];

// Sends one request from a dialog: its button waits, a refusal shows in the dialog and keeps the entries.
// With `queue` (the label of a logged meal, #4915) a request that cannot reach the server waits in the outbox.
async function nutritionTemplateSend(ui, path, body, done, pressed = ui.form.querySelector("button[type=submit]"), queue = null) {
  // One write at a time: every button of the dialog waits, the pressed one with its spinner.
  const buttons = [...ui.form.querySelectorAll("button")];
  for (const button of buttons) button.disabled = true;
  setSaving(pressed, true);
  let result;
  try {
    result = queue
      ? await saveOwnEntry({ kind: queue.kind, method: "POST", path, payload: body, queuedPayload: queuedMealPayload(body), label: queue.label })
      : await api(path, { method: "POST", body: JSON.stringify(body) });
  } catch (error) {
    for (const button of buttons) button.disabled = false;
    setSaving(pressed, false);
    if (!isSessionEndedError(error)) ui.status.textContent = error.message;
    return;
  }
  ui.dialog.close();
  if (result.outboxEntry) { nutritionTemplateStatus().textContent = `${result.outboxEntry.label} wartet, noch nicht gesendet.`; return; }
  // `done` may be built from the answer; a copy answers a list of changes (#5004).
  await nutritionTemplateChanged(typeof done === "function" ? done(result) : done, result.changes || result.change, result);
}

// The outbox label of a saved or composed meal: its name and, when chosen, its meal type.
function nutritionQueuedMeal(kind, name, mealType = "") {
  return { kind, label: `„${name}“` + (mealType ? ` als ${NUTRITION_MEAL_LABELS[mealType]}` : "") };
}

// A batch meal is logged by the cooked grams eaten, never by portions (#4916).
const NUTRITION_POT_SHARES = [["¼", 1 / 4], ["⅓", 1 / 3], ["½", 1 / 2], ["Alles", 1]];

// The chips for a share of the pot and the line with the values of the typed grams, as the server will scale them.
function nutritionPotLogFields(template) {
  const pot = template.cooked_weight_g;
  const grams = h("input", { name: "cooked_g", type: "number", min: 0.01, max: pot * 20, step: "any", required: true, inputMode: "decimal" });
  const radios = NUTRITION_POT_SHARES.map(() => h("input", { type: "radio", name: "pot_share" }));
  const labels = NUTRITION_POT_SHARES.map(() => h("span"));
  // The chips' grams are the shares of this cook's weight, which the server deducts (#5000); the saved weight
  // until the cook is read.
  const cook = (weight) => {
    const of = Number(weight) > 0 ? Number(weight) : pot;
    NUTRITION_POT_SHARES.forEach(([label, share], index) => {
      radios[index].value = String(share === 1 ? of : Math.round(of * share));
      labels[index].textContent = `${label} · ${nutritionNumber(radios[index].value)} g`;
    });
  };
  cook(pot);
  const chips = h("fieldset", "chip-field", h("legend", null, "Anteil vom Topf"), h("div", "chip-group", radios.map((radio, index) => h("label", "chip", radio, labels[index]))));
  const live = h("p", { "aria-live": "polite" });
  // The share of a chosen chip, else null: the server takes that share of the cook's own weight (#5000).
  const share = () => {
    const index = radios.findIndex((radio) => radio.checked && Number(radio.value) === Number(grams.value));
    return index < 0 ? null : NUTRITION_POT_SHARES[index][1];
  };
  const show = (event) => {
    // A chip fills the grams; a typed amount keeps a chip only while it is that chip's amount.
    if (event.target.name === "pot_share") grams.value = event.target.value;
    else for (const chip of radios) chip.checked = Number(chip.value) === Number(grams.value) && chip.checked;
    const amount = Number(grams.value);
    // A share scales the saved values by that share, typed grams by their part of the saved pot, as the server does.
    const factor = share() ?? amount / pot;
    const scaled = (value) => nutritionNumber(value == null ? null : Number(value) * factor);
    live.replaceChildren(...(grams.value !== "" && amount > 0
      ? [h("strong", null, `${Math.round(template.kcal * factor)} kcal`), ` · KH ${scaled(template.carbs_g)} g · Protein ${scaled(template.protein_g)} g · Fett ${scaled(template.fat_g)} g`]
      : []));
  };
  return { fields: [h("label", null, "Menge (g)", grams), chips, live], show, share, cook };
}

// "Do. 17.12." for an ISO day (#5000).
function nutritionPotDay(day) {
  const weekday = new Intl.DateTimeFormat("de-DE", { weekday: "short", timeZone: "UTC" }).format(new Date(`${day}T12:00:00Z`)).replace(".", "");
  return `${weekday}. ${day.slice(8, 10)}.${day.slice(5, 7)}.`;
}

// The line of a pot's cook (#5000): what is left of it, what is planned, the last day it keeps; the server
// lists no pot without a cook, with nothing left or past that day.
function nutritionPotLine(pot) {
  if (!pot) return "Kein Kochtag eingetragen.";
  const grams = (value) => `${AppFormat.number(value, { digits: 0 })} g`;
  return [`Rest ${grams(pot.remaining_g)} von ${grams(pot.cooked_weight_g)}`, pot.planned_g > 0 ? `verplant ${grams(pot.planned_g)}` : "", `haltbar bis ${nutritionPotDay(pot.use_by)}`].filter(Boolean).join(" · ");
}

// Under a pot's title: the remainder line and "Gekocht (g)" with "Heute gekocht", which stores today as the cook
// day and shows its receipt (#5000). The line fills when the read returns.
function nutritionPotCookFields(template, dialog, onPot = () => {}) {
  const line = h("p", "tab-sync-detail");
  const weight = h("input", { name: "pot_cooked_g", type: "number", min: 0.01, max: 50000, step: "any", inputMode: "decimal", value: template.cooked_weight_g });
  const cooked = h("button", { type: "button", className: "secondary-button" }, "Heute gekocht");
  const send = () => {
    const grams = Number(weight.value);
    const ui = dialog();
    if (!(weight.value !== "" && grams > 0 && grams <= 50000)) { ui.status.textContent = "Das gekochte Gewicht liegt über 0 und höchstens bei 50.000 g."; return; }
    void nutritionTemplateSend(ui, "/api/nutrition/pot-cook", { id: template.id, cooked_weight_g: grams }, "Topf als gekocht eingetragen.", cooked);
  };
  cooked.addEventListener("click", send);
  // Enter in this field cooks; the log form's submit is the amount's.
  weight.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); send(); } });
  void api(`/api/nutrition/pot-cook?id=${encodeURIComponent(template.id)}`).then(({ pot }) => { line.replaceChildren(nutritionPotLine(pot)); onPot(pot); }, () => {});
  return [line, h("div", "edit-controls", h("label", null, "Gekocht (g)", weight), cooked)];
}

function openNutritionTemplateLog(template, mealType = "", draft = false) {
  const pot = Boolean(template.cooked_weight_g);
  const amount = pot
    ? nutritionPotLogFields(template)
    : { fields: [h("label", null, "Portionen", h("input", { name: "portions", type: "number", min: 0.01, max: 20, step: "any", required: true, value: 1, inputMode: "decimal" }))] };
  const save = h("button", { type: "submit" }, draft ? "Als Entwurf eintragen" : "Eintragen");
  // A pot's cook comes under the title, before the amount; its button sends through the dialog built below.
  let ui;
  const cook = pot ? nutritionPotCookFields(template, () => ui, (found) => amount.cook(found?.cooked_weight_g)) : [];
  ui = nutritionTemplateDialog(template.name, [...cook, ...amount.fields, ...nutritionTemplateDayFields(nutritionSelectedDay(), mealType)], save);
  if (pot) ui.form.addEventListener("input", amount.show);
  ui.form.addEventListener("submit", (event) => {
    event.preventDefault();
    // A chosen share of the pot goes as that share; typed grams as grams.
    const chip = pot ? amount.share() : null;
    let size = { portions: chip ?? Number(ui.form.elements.portions?.value) };
    if (pot && chip == null) size = { cooked_g: Number(ui.form.elements.cooked_g.value) };
    const fields = nutritionTemplateMealFields(ui.form);
    void nutritionTemplateSend(ui, "/api/nutrition/templates/log", { id: template.id, ...size, ...fields, ...(draft ? { planned: true } : {}) }, draft ? "Entwurf geplant." : "Mahlzeit eingetragen.", undefined, draft ? null : nutritionQueuedMeal("meal-saved", template.name, fields.meal_type));
  });
  showAccessibleDialog(ui.dialog);
}

// The weighed cooked total of a whole pot (#4916); a saved pot always keeps one.
const nutritionPotWeightField = (value = "", required = false) => h("label", null, "Gekocht gewogen, ganzer Topf (g)", h("input", { name: "cooked_weight_g", type: "number", min: 0.01, max: 50000, step: "any", required, value, inputMode: "decimal" }));

function openNutritionTemplateEdit(template) {
  const name = h("label", null, "Name", h("input", { name: "name", maxLength: 120, required: true, autocomplete: "off", value: template.name }));
  const description = h("label", null, "Beschreibung", h("textarea", { name: "description", rows: 2, maxLength: 500, required: true, value: template.description || "" }));
  const pot = template.cooked_weight_g ? nutritionPotWeightField(template.cooked_weight_g, true) : null;
  const save = h("button", { type: "submit", className: "push-button" }, "Speichern");
  const ui = nutritionTemplateDialog("Gespeicherte Mahlzeit", [name, description, ...(pot ? [pot] : [])], save);
  ui.form.addEventListener("submit", (event) => {
    event.preventDefault();
    const weight = pot ? { cooked_weight_g: Number(ui.form.elements.cooked_weight_g.value) } : {};
    void nutritionTemplateSend(ui, "/api/nutrition/templates", { id: template.id, name: ui.form.elements.name.value.trim(), description: ui.form.elements.description.value.trim(), ...weight }, "Gespeicherte Mahlzeit geändert.");
  });
  showAccessibleDialog(ui.dialog);
}

// Acts at once, like the diary's delete (#3934): "Rückgängig" in the receipt takes the question's place.
async function deleteNutritionTemplate(template, button) {
  setSaving(button, true);
  try {
    const result = await api("/api/nutrition/templates/delete", { method: "POST", body: JSON.stringify({ id: template.id, confirmed: true }) });
    await nutritionTemplateChanged("Gespeicherte Mahlzeit gelöscht.", result.change);
  } catch (error) {
    setSaving(button, false);
    if (!isSessionEndedError(error)) toast(error.message, true);
  }
}

// "Als Mahlzeit speichern" on a diary card: the server copies the meal's values; only the name is asked.
function openNutritionTemplateFromEntry(item) {
  const name = h("label", null, "Name", h("input", { name: "name", maxLength: 120, required: true, autocomplete: "off", value: String(item.description || "").slice(0, 120) }));
  const save = h("button", { type: "submit", className: "push-button" }, "Speichern");
  const ui = nutritionTemplateDialog("Als Mahlzeit speichern", [name], save);
  ui.form.addEventListener("submit", (event) => {
    event.preventDefault();
    void nutritionTemplateSend(ui, "/api/nutrition/templates/from-entry", { id: item.id, name: ui.form.elements.name.value.trim() }, "Mahlzeit gespeichert.");
  });
  showAccessibleDialog(ui.dialog);
}

// An estimated component, as the server takes it (the MCP tool's "estimate" kind): the values are the
// portion's own, an empty macro stays unknown.
function nutritionEstimateComponent(name, kcal, carbs, protein, fat) {
  const macro = (text) => (String(text).trim() === "" ? null : Number(text));
  return { kind: "estimate", name: String(name).trim(), amount: 1, unit: "portion", kcal: macro(kcal), carbs_g: macro(carbs), protein_g: macro(protein), fat_g: macro(fat) };
}

// The components of a composed meal, as the server takes them; a food never carries a nutrient value.
function nutritionComposeComponents(rows) {
  return rows.map((row) => row.key === "estimate" ? row.component : { kind: row.key === "food_id" ? "database" : "local_product", [row.key]: row.id, amount: Number(row.amount), unit: row.unit });
}

function nutritionComposeEstimateRow(rows, row, redraw) {
  const remove = messageActionButton("trash", `${row.name} entfernen`);
  remove.addEventListener("click", () => { rows.splice(rows.indexOf(row), 1); redraw(); });
  const chip = createStatusChip("Schätzung", "estimate");
  chip.classList.add("estimate-chip");
  const title = h("div", null, h("strong", null, row.name), " ", chip, h("br"), h("small", null, `Schätzung · ${nutritionNumber(row.component.kcal)} kcal`));
  return h("li", "edit-row", title, h("div", "edit-controls", h("span", null, "1 Portion"), h("div", "push", remove)));
}

function nutritionComposeRow(rows, row, redraw) {
  if (row.key === "estimate") return nutritionComposeEstimateRow(rows, row, redraw);
  const amount = h("input", { type: "number", value: row.amount, min: 0, max: 10000, step: "any", required: true, inputMode: "decimal", "aria-label": `Menge ${row.name}` });
  amount.addEventListener("input", () => { row.amount = amount.value; });
  const remove = messageActionButton("trash", `${row.name} entfernen`);
  remove.addEventListener("click", () => { rows.splice(rows.indexOf(row), 1); redraw(); });
  return h("li", "edit-row", h("div", null, h("strong", null, row.name)), h("div", "edit-controls", h("label", "edit-amount", amount, h("span", null, row.unit)), h("div", "push", remove)));
}

async function searchNutritionCompose(ui, rows, redraw, results) {
  const query = ui.form.elements.query.value.trim();
  if (query.length < 2) { ui.status.textContent = "Mindestens 2 Zeichen."; return; }
  ui.status.textContent = "Suche läuft …";
  results.replaceChildren();
  // A newer search or a pick makes this one stale: it no longer touches the status or the results.
  const sequence = ui.searchSequence = (ui.searchSequence || 0) + 1;
  const current = () => ui.searchSequence === sequence;
  try {
    const { foods = [] } = await api("/api/nutrition/products/lookup", { method: "POST", body: JSON.stringify({ query }) });
    if (!current()) return;
    const keep = (found) => found.map((food) => ({ ...normalizeNutritionProduct(food), id: food.id })).filter((food) => food.id && NUTRITION_MEAL_UNITS.has(food.basis_unit));
    const entry = (food) => {
      const prefix = NUTRITION_FOOD_ID.exec(String(food.id))?.[1];
      const name = [food.brand, food.name].filter(Boolean).join(" · ");
      const pick = h("button", { type: "button", className: "swap-result" }, h("strong", null, name), h("span", "origin", prefix ? NUTRITION_FOOD_ORIGINS[prefix] : nutritionDatabaseLabel(food) || "Eigenes Produkt"));
      pick.addEventListener("click", () => {
        rows.push({ key: prefix ? "food_id" : "product_id", id: food.id, name, unit: food.basis_unit, amount: String(food.basis_unit === "portion" ? 1 : food.basis_amount || 100) });
        ui.searchSequence += 1;
        results.replaceChildren();
        redraw();
      });
      return h("li", null, pick);
    };
    ui.status.textContent = "";
    nutritionSearchSections({ results, status: ui.status, query, own: foods, keep, entry, current });
  } catch (error) {
    if (current() && !isSessionEndedError(error)) ui.status.textContent = `Suche fehlgeschlagen: ${error.message}`;
  }
}

// The composer's rows of a meal's components (#4993): a saved product or database food by its id and amount, any
// other component (an estimate, a typed meal) as an estimate with its own values, as uncertain as the meal was
// marked; an unknown energy stays unknown, and the composer refuses it.
function nutritionComposeRowsOf(components, uncertain = false) {
  return components.map((component) => {
    const basis = component.nutrition_basis || {};
    const productId = basis.product?.id;
    const id = productId ?? basis.food?.id;
    if (id) return { key: productId ? "product_id" : "food_id", id, name: component.name, unit: component.unit, amount: String(component.amount) };
    const estimate = nutritionEstimateComponent(component.name, component.kcal ?? "", component.carbs_g ?? "", component.protein_g ?? "", component.fat_g ?? "");
    return { key: "estimate", component: estimate, name: estimate.name, uncertain };
  });
}

// "Als Mahlzeit speichern" on a draft card: the composer opens with the draft's name, foods and amounts; it saves
// as any composed meal does.
async function openNutritionComposeFromDraft(item, button) {
  setSaving(button, true);
  try {
    const { components } = await api(`/api/nutrition/entry/components?id=${encodeURIComponent(item.id)}`);
    // A saved meal's or product's draft reads "Name · 1 Portion: …": the name is the part before the dot.
    const name = String(item.description || "").split(" · ")[0].slice(0, 120);
    openNutritionCompose({ name, rows: nutritionComposeRowsOf(components, item.estimate_uncertain === true) });
  } catch (error) {
    if (!isSessionEndedError(error)) nutritionTemplateStatus().textContent = `Mahlzeit konnte nicht geladen werden: ${error.message}`;
  }
  setSaving(button, false);
}

// "Mahlzeit zusammenstellen": foods with amounts, then logged in the diary or kept as a saved meal.
function openNutritionCompose(prefill = {}) {
  const rows = prefill.rows ?? [];
  const list = h("ul", "edit-list");
  const results = h("div", "swap-sections");
  const log = h("button", { type: "button" }, "Eintragen");
  const keep = h("button", { type: "button", className: "secondary-button" }, "Als Mahlzeit speichern");
  const search = h("button", { type: "button", className: "secondary-button" }, "Suchen");
  const estimate = h("button", { type: "button", className: "secondary-button" }, "Schätzung hinzufügen");
  const pot = nutritionPotWeightField();
  const fields = [
    h("label", null, "Name", h("input", { name: "name", maxLength: 120, required: true, autocomplete: "off", value: prefill.name ?? "" })),
    list,
    h("label", null, "Zutat suchen", h("input", { name: "query", type: "search", autocomplete: "off", placeholder: "Name, Marke oder EAN" })),
    search, estimate, results,
    pot,
    ...nutritionTemplateDayFields(nutritionSelectedDay()),
  ];
  const ui = nutritionTemplateDialog("Mahlzeit zusammenstellen", fields, keep, log);
  const redraw = () => list.replaceChildren(...rows.map((row) => nutritionComposeRow(rows, row, redraw)));
  redraw();
  estimate.addEventListener("click", () => {
    const number = (name, label, extra) => h("label", null, label, h("input", { name, type: "number", min: 0, step: "any", inputMode: "decimal", ...extra }));
    const add = h("button", { type: "button", className: "push-button" }, "Übernehmen");
    const cancel = h("button", { type: "button", className: "secondary-button" }, "Abbrechen");
    const fieldset = h("fieldset", "chip-field", h("legend", null, "Schätzung hinzufügen"),
      h("div", "form-grid",
        h("label", null, "Name", h("input", { name: "estimate_name", maxLength: 120, required: true, autocomplete: "off" })),
        number("estimate_kcal", "kcal", { required: true, max: 10000 }),
        number("estimate_carbs_g", "Kohlenhydrate (g)", { max: 1000 }),
        number("estimate_protein_g", "Eiweiß (g)", { max: 1000 }),
        number("estimate_fat_g", "Fett (g)", { max: 1000 })),
      h("label", "chip", h("input", { type: "checkbox", name: "estimate_uncertain", checked: true }), h("span", null, "Mengen nur geschätzt")),
      h("div", "dialog-actions", cancel, add));
    const close = () => { fieldset.remove(); estimate.hidden = false; };
    cancel.addEventListener("click", close);
    add.addEventListener("click", () => {
      if (![...fieldset.elements].every((control) => control.reportValidity())) return;
      const value = (name) => fieldset.elements[name].value;
      const component = nutritionEstimateComponent(value("estimate_name"), value("estimate_kcal"), value("estimate_carbs_g"), value("estimate_protein_g"), value("estimate_fat_g"));
      // "Mengen nur geschätzt" belongs to its row, so removing the row also drops the flag.
      rows.push({ key: "estimate", component, name: component.name, uncertain: fieldset.elements.estimate_uncertain.checked });
      close();
      redraw();
    });
    fieldset.addEventListener("keydown", (event) => { if (event.key === "Enter" && event.target.tagName === "INPUT") { event.preventDefault(); add.click(); } });
    estimate.hidden = true;
    estimate.after(fieldset);
    fieldset.elements.estimate_name.focus();
  });
  const body = () => ({ name: ui.form.elements.name.value.trim(), components: nutritionComposeComponents(rows), estimate_uncertain: rows.some((row) => row.key === "estimate" && row.uncertain) });
  const ready = () => {
    if (!rows.length) { ui.status.textContent = "Mindestens eine Zutat."; return false; }
    // A prefilled estimate may lack its energy; it stays unknown, never 0.
    const unknown = rows.find((row) => row.key === "estimate" && row.component.kcal === null);
    if (unknown) { ui.status.textContent = `„${unknown.name}“ hat keine kcal.`; return false; }
    return ui.form.reportValidity();
  };
  search.addEventListener("click", () => void searchNutritionCompose(ui, rows, redraw, results));
  ui.form.elements.query.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); search.click(); } });
  // Enter in a field writes nothing: the athlete presses "Eintragen" or "Als Mahlzeit speichern".
  ui.form.addEventListener("submit", (event) => event.preventDefault());
  log.addEventListener("click", () => {
    if (!ready()) return;
    const { name, components, estimate_uncertain } = body();
    const fields = nutritionTemplateMealFields(ui.form);
    void nutritionTemplateSend(ui, "/api/nutrition/entry", { description: name, components, ...(estimate_uncertain ? { estimate_uncertain } : {}), ...fields }, "Mahlzeit eingetragen.", log, nutritionQueuedMeal("meal-composed", name, fields.meal_type));
  });
  // A weighed pot is kept as a saved meal and logged per portion from there, never directly.
  const weight = ui.form.elements.cooked_weight_g;
  weight.addEventListener("input", () => {
    keep.textContent = weight.value.trim() ? "Als Topf speichern" : "Als Mahlzeit speichern";
    log.hidden = Boolean(weight.value.trim());
  });
  keep.addEventListener("click", () => {
    if (!ready()) return;
    const { name, components } = body();
    const pot = weight.value.trim() ? { cooked_weight_g: Number(weight.value) } : {};
    void nutritionTemplateSend(ui, "/api/nutrition/templates", { name, description: rows.map((row) => row.name).join(", ").slice(0, 500), components, ...pot }, "Mahlzeit gespeichert.", keep);
  });
  showAccessibleDialog(ui.dialog);
}

// "+ Mahlzeit" under the diary day (#4304): a meal type, the search over products and foods, and the
// saved meals. A picked food asks for its amount and becomes a new meal of the shown day (the outbox's
// edit knows products only); a saved meal is logged at once. All three wait in the outbox when offline.
const NUTRITION_ADD_TYPES = ["breakfast", "lunch", "dinner", "snack"];

// Today the type the server gives a meal without one at this hour (backend/nutrition/models.py
// meal_type_from_hour, in the profile's zone); another day starts as a snack, like "Neuer Snack" (#4271).
function nutritionAddMealType() {
  if (nutritionSelectedDay() !== todayIso()) return "snack";
  const parts = new Intl.DateTimeFormat("de-DE", { hour: "2-digit", hourCycle: "h23", timeZone: state.data?.profile?.timezone || undefined }).formatToParts(new Date());
  const hour = Number(parts.find((part) => part.type === "hour")?.value);
  if (hour >= 5 && hour < 11) return "breakfast";
  if (hour >= 11 && hour < 15) return "lunch";
  return hour >= 18 && hour < 23 ? "dinner" : "snack";
}

// The body of a picked product or database food as a new meal of the shown day; a draft carries `planned`.
function nutritionAddedMealPayload(row, mealType, draft) {
  const base = { amount: Number(row.amount), unit: row.unit, meal_type: mealType, meal_date: nutritionSelectedDay(), source: "manual", ...(draft ? { planned: true } : {}) };
  if (row.key === "product_id") return { product_id: row.id, ...base };
  const { amount, unit, ...meal } = base;
  return { description: row.name, components: [{ kind: "database", food_id: row.id, amount, unit }], ...meal };
}

// A draft is never queued: an outbox copy would lose its mark and log an eaten meal.
function nutritionAddedMealSave(row, payload, label, draft) {
  if (draft) return api("/api/nutrition/entry", { method: "POST", body: JSON.stringify(payload) });
  // A product waits as an editable "meal"; a food of the database as a composed one.
  return saveOwnEntry({ kind: row.key === "product_id" ? "meal" : "meal-composed", method: "POST", path: "/api/nutrition/entry", payload, queuedPayload: queuedMealPayload(payload), label: `„${row.name}“ als ${label}` });
}

async function logNutritionAddedMeal(ui, row, log, draft = false) {
  const mealType = ui.form.elements.meal_type.value;
  const label = NUTRITION_MEAL_LABELS[mealType] + (draft ? " (Entwurf)" : "");
  const payload = nutritionAddedMealPayload(row, mealType, draft);
  // One write at a time: every button of the dialog waits.
  const buttons = [...ui.form.querySelectorAll("button")];
  for (const button of buttons) button.disabled = true;
  setSaving(log, true);
  const generation = state.sessionGeneration;
  try {
    const result = await nutritionAddedMealSave(row, payload, label, draft);
    if (generation !== state.sessionGeneration) return;
    ui.dialog.close();
    if (result.outboxEntry) { nutritionTemplateStatus().textContent = `„${row.name}“ wartet, noch nicht gesendet.`; return; }
    await nutritionTemplateChanged(`„${row.name}“ als ${label} ${draft ? "geplant" : "erfasst"}.`, result.change, result);
  } catch (error) {
    for (const button of buttons) button.disabled = false;
    setSaving(log, false);
    if (!isSessionEndedError(error)) ui.status.textContent = error.message;
  }
}

// The eating-out placeholder (#5003): a draft of estimated kcal, its macros optional (unknown when empty), marked
// "Menge geschätzt" so the shopping list skips it.
const NUTRITION_EAT_OUT_MACROS = [["carbs_g", "Kohlenhydrate g"], ["protein_g", "Eiweiß g"], ["fat_g", "Fett g"]];

function nutritionEatOutFields() {
  const number = (name, label, min, max, step = "any") => h("label", null, label, h("input", { name, type: "number", inputMode: "decimal", min, max, step }));
  const add = h("button", { type: "button", className: "secondary-button" }, "Auswärts eintragen");
  const box = h("div", "nutrition-eat-out",
    h("h3", null, "Auswärts essen"),
    h("label", null, "Was", h("input", { name: "away_name", type: "text", maxLength: 120, placeholder: "Restaurant" })),
    number("away_kcal", "kcal (geschätzt)", "1", "10000", "1"),
    h("div", "nutrition-eat-out-macros", NUTRITION_EAT_OUT_MACROS.map(([key, label]) => number(`away_${key}`, label, "0", "1000"))),
    add);
  return { box, add };
}

function saveNutritionEatOut(ui, add) {
  const fields = ui.form.elements;
  const kcal = fields.away_kcal;
  kcal.required = true;
  const valid = [fields.away_name, kcal, ...NUTRITION_EAT_OUT_MACROS.map(([key]) => fields[`away_${key}`])].every((field) => field.reportValidity());
  kcal.required = false;
  if (!valid) return;
  const name = fields.away_name.value.trim() || "Auswärts essen";
  const mealType = fields.meal_type.value;
  const macros = NUTRITION_EAT_OUT_MACROS.filter(([key]) => fields[`away_${key}`].value !== "").map(([key]) => [key, Number(fields[`away_${key}`].value)]);
  void nutritionTemplateSend(ui, "/api/nutrition/entry", {
    description: name, kcal: Number(kcal.value), ...Object.fromEntries(macros), meal_type: mealType,
    meal_date: nutritionSelectedDay(), source: "manual", planned: true, estimate_uncertain: true,
  }, `„${name}“ als ${NUTRITION_MEAL_LABELS[mealType]} (Entwurf) geplant.`, add);
}

// "+ Entwurf" (#4978) opens the same sheet for a draft meal of today to today + 7: it saves with `planned`
// and counts nowhere until "Gegessen".
async function openNutritionAddMeal(draft = false) {
  const rows = [];
  const list = h("ul", "edit-list");
  const results = h("div", "swap-sections");
  const saved = h("div", "nutrition-add-saved");
  const log = h("button", { type: "button", className: "push-button", hidden: true }, draft ? "Als Entwurf eintragen" : "Eintragen");
  const search = h("button", { type: "button", className: "secondary-button" }, "Suchen");
  const chosen = nutritionAddMealType();
  const types = h("fieldset", "chip-field", h("legend", null, "Mahlzeit"), h("div", "chip-group", NUTRITION_ADD_TYPES.map((type) =>
    h("label", "chip", h("input", { type: "radio", name: "meal_type", value: type, checked: type === chosen }), h("span", null, NUTRITION_MEAL_LABELS[type])))));
  const away = draft ? nutritionEatOutFields() : null;
  const fields = [
    types,
    ...(away ? [away.box, h("h3", null, "Produkt oder Gericht")] : []),
    h("label", null, "Produkt oder Lebensmittel", h("input", { name: "query", type: "search", autocomplete: "off" })),
    search, results, list, saved,
  ];
  const ui = nutritionTemplateDialog(draft ? "Entwurf hinzufügen" : "Mahlzeit hinzufügen", fields, log);
  away?.add.addEventListener("click", () => saveNutritionEatOut(ui, away.add));
  // One food per meal here: a new pick replaces the earlier one.
  const redraw = () => {
    rows.splice(0, rows.length - 1);
    list.replaceChildren(...rows.map((row) => nutritionComposeRow(rows, row, redraw)));
    log.hidden = !rows.length;
    list.querySelector("input")?.focus();
  };
  search.addEventListener("click", () => void searchNutritionCompose(ui, rows, redraw, results));
  ui.form.elements.query.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); search.click(); } });
  ui.form.addEventListener("submit", (event) => event.preventDefault());
  log.addEventListener("click", () => { if (rows.length && ui.form.reportValidity()) void logNutritionAddedMeal(ui, rows[0], log, draft); });
  showAccessibleDialog(ui.dialog);
  try {
    const { templates = [] } = await api("/api/nutrition/templates");
    if (!ui.dialog.isConnected || !templates.length) return;
    saved.replaceChildren(h("h3", null, "Gespeicherte Mahlzeiten"), h("div", "chip-group", templates.map((template) => {
      const pick = h("button", { type: "button", className: "secondary-button" }, template.name);
      // A pot is never logged whole at one tap: its dialog asks for the grams.
      pick.addEventListener("click", () => {
        const mealType = ui.form.elements.meal_type.value;
        if (!template.cooked_weight_g) { void nutritionTemplateSend(ui, "/api/nutrition/templates/log", { id: template.id, portions: 1, meal_date: nutritionSelectedDay(), meal_type: mealType, ...(draft ? { planned: true } : {}) }, `„${template.name}“ ${draft ? "als Entwurf geplant" : "eingetragen"}.`, pick, draft ? null : nutritionQueuedMeal("meal-saved", template.name, mealType)); return; }
        ui.dialog.close();
        openNutritionTemplateLog(template, mealType, draft);
      });
      return pick;
    })));
  } catch (error) {
    if (!isSessionEndedError(error)) saved.replaceChildren(h("p", "tab-sync-detail", `Gespeicherte Mahlzeiten konnten nicht geladen werden: ${error.message}`));
  }
}

// One-tap relog (#4915): under the day's totals the most frequent meals of the meal type "+ Mahlzeit" would
// preselect (server ranking from the diary) and "<meal> vom Vortag". A tap logs the stored meal on the shown
// day and shows the receipt; offline it waits in the outbox.
let nutritionRelogReads = 0;

async function renderNutritionRelog(day) {
  const strip = document.querySelector("#nutritionRelog");
  if (!strip) return;
  const read = ++nutritionRelogReads;
  const type = nutritionAddMealType();
  let found;
  try {
    found = day > todayIso() ? null : await api(`/api/nutrition/frequent?meal_type=${type}&date=${day}`);
  } catch { found = null; }
  if (read !== nutritionRelogReads) return;
  const label = NUTRITION_MEAL_LABELS[type];
  const chips = (found?.frequent || []).map((meal) => {
    const chip = h("button", { type: "button", className: "secondary-button relog-chip", title: meal.description }, h("strong", null, meal.description), h("small", null, `${nutritionNumber(meal.kcal)} kcal`));
    chip.addEventListener("click", () => void relogNutritionMeal(chip, { id: meal.id, meal_date: day, meal_type: type }, `„${meal.description}“`));
    return chip;
  });
  if (found?.previous.count) {
    const copy = h("button", { type: "button", className: "secondary-button relog-chip" }, h("strong", null, `${label} ${day === todayIso() ? "von gestern" : "vom Vortag"}`));
    copy.addEventListener("click", () => void relogNutritionMeal(copy, { from_date: found.previous.date, meal_date: day, meal_type: type }, `${label} vom ${dateLabel(found.previous.date)}`));
    chips.push(copy);
  }
  strip.hidden = !chips.length;
  strip.replaceChildren(h("legend", "sr-only", `Häufig: ${label}`), ...chips);
}

async function relogNutritionMeal(button, payload, name) {
  const status = document.querySelector("#nutritionStatus");
  const generation = state.sessionGeneration;
  setSaving(button, true);
  try {
    const result = await saveOwnEntry({ kind: "meal-relog", method: "POST", path: "/api/nutrition/entry/relog", payload, label: name });
    if (generation !== state.sessionGeneration) return;
    if (result.outboxEntry) { setSaving(button, false); status.textContent = `${name} wartet, noch nicht gesendet.`; return; }
    const reload = async () => { resetEnergy(); await loadNutrition({ preserve: true }); };
    await reload().catch(() => {});
    setSaving(button, false);
    showNutritionReceipt(status, `${name} eingetragen.`, result.changes, reload);
  } catch (error) {
    setSaving(button, false);
    if (!isSessionEndedError(error)) status.textContent = `${name} konnte nicht eingetragen werden: ${error.message}`;
  }
}

// "Tag kopieren" (#5004): the eaten meals of a past day, chosen, become drafts of a day from today to today + 7,
// each at its time and meal type. A draft is never queued offline, so this sends at once.
const nutritionChip = (type, name, value, label, checked) =>
  h("label", "chip", h("input", { type, name, value, checked }), h("span", null, label));

// "Heute" or "Mo. 14.".
function nutritionDraftDayLabel(day) {
  if (day === todayIso()) return "Heute";
  const parts = new Intl.DateTimeFormat("de-DE", { weekday: "short", day: "numeric", timeZone: "UTC" }).formatToParts(new Date(`${day}T12:00:00Z`));
  const part = (type) => parts.find((item) => item.type === type).value;
  return `${part("weekday")} ${part("day")}.`;
}

const nutritionDraftDays = () => Array.from({ length: NUTRITION_DRAFT_DAYS + 1 }, (_, count) => addDateKey(todayIso(), count));

function openNutritionCopyDay() {
  const entries = nutritionShownDay?.entries || [];
  if (!entries.length) return;
  const target = h("fieldset", "chip-field", h("legend", null, "Nach"), h("div", "chip-group", nutritionDraftDays().map((day, index) =>
    nutritionChip("radio", "to", day, nutritionDraftDayLabel(day), index === 1))));
  const meals = h("fieldset", "chip-field", h("legend", null, "Mahlzeiten"), h("div", "chip-group", entries.map((entry) => {
    const time = entry.logged_time_known ? `${String(entry.logged_at).slice(11, 16)} ` : "";
    return nutritionChip("checkbox", "meal", entry.id, `${time}${entry.description.split(" · ")[0]}`, true);
  })));
  const copy = h("button", { type: "button", className: "push-button" }, "Kopieren");
  const ui = nutritionTemplateDialog("Tag als Entwurf kopieren", [target, meals], copy);
  ui.form.addEventListener("submit", (event) => event.preventDefault());
  copy.addEventListener("click", () => {
    const ids = [...ui.form.querySelectorAll("input[name=meal]:checked")].map((input) => input.value);
    if (!ids.length) { ui.status.textContent = "Wähle mindestens eine Mahlzeit."; return; }
    const to = ui.form.querySelector("input[name=to]:checked").value;
    void nutritionTemplateSend(ui, "/api/nutrition/entry/relog", { ids, planned: true, meal_date: to },
      `${ids.length} ${ids.length === 1 ? "Mahlzeit" : "Mahlzeiten"} als Entwurf für ${nutritionDraftDayLabel(to)} kopiert.`, copy);
  });
  showAccessibleDialog(ui.dialog);
}

// "Wochenvorlagen" (#5004): the last 7 eaten days kept per week type, planned as drafts from today or tomorrow.
// A saved type is replaced only after the question; the server refuses without `replace`.
const NUTRITION_WEEK_TEMPLATES = "/api/nutrition/week-templates";

async function openNutritionWeekTemplates() {
  let found;
  try { found = await api(NUTRITION_WEEK_TEMPLATES); } catch (error) {
    if (!isSessionEndedError(error)) nutritionTemplateStatus().textContent = `Wochenvorlagen konnten nicht geladen werden: ${error.message}`;
    return;
  }
  const saved = new Set(found.templates.map((template) => template.kind));
  const rows = found.templates.map((template) => {
    const plan = (label, start) => {
      const button = h("button", { type: "button", className: "secondary-button" }, label);
      button.addEventListener("click", () => void nutritionTemplateSend(ui, `${NUTRITION_WEEK_TEMPLATES}/apply`, { kind: template.kind, start_date: start }, (result) => result.message, button));
      return button;
    };
    const average = template.avg_kcal === null ? "" : ` · Ø ${AppFormat.number(template.avg_kcal, { digits: 0 })} kcal`;
    return h("li", "edit-row", h("strong", null, template.name),
      h("small", null, `${template.days} Tage · ${template.meals} Mahlzeiten${average}`),
      h("div", "edit-controls", plan("Ab heute planen", todayIso()), plan("Ab morgen planen", addDateKey(todayIso(), 1))));
  });
  const kinds = h("fieldset", "chip-field", h("legend", null, "Letzte 7 Tage speichern als"), h("div", "chip-group", found.kinds.map((item) =>
    nutritionChip("radio", "kind", item.kind, item.name, false))));
  const save = h("button", { type: "button", className: "push-button" }, "Speichern");
  const ui = nutritionTemplateDialog("Wochenvorlagen", [...(rows.length ? [h("ul", "edit-list", rows)] : []), kinds], save);
  ui.form.addEventListener("submit", (event) => event.preventDefault());
  save.addEventListener("click", async () => {
    const chosen = ui.form.querySelector("input[name=kind]:checked");
    if (!chosen) { ui.status.textContent = "Wähle einen Typ."; return; }
    const kind = found.kinds.find((item) => item.kind === chosen.value);
    if (saved.has(kind.kind) && !await requestConfirmation("Sie wird durch die letzten 7 Tage ersetzt.", { title: `Vorlage „${kind.name}“ ersetzen?`, confirmLabel: "Ersetzen" })) return;
    void nutritionTemplateSend(ui, NUTRITION_WEEK_TEMPLATES, { kind: kind.kind, replace: saved.has(kind.kind) }, `Vorlage „${kind.name}“ gespeichert.`, save);
  });
  showAccessibleDialog(ui.dialog);
}

document.querySelector("#nutritionCopyDay")?.addEventListener("click", openNutritionCopyDay);
document.querySelector("#nutritionWeekTemplates")?.addEventListener("click", () => void openNutritionWeekTemplates());

// "Einkaufsliste (n)" under the diary day (#4933): the products of the draft meals of today to the day chosen
// under "Bis" (#5002) with their totals, a sheet with a check per row. The last list is kept on the device, so
// the sheet opens offline; a check shows at once and waits in the outbox when offline (the server stores the
// amount bought: more planned later leaves only the difference).
const NUTRITION_SHOPPING = "/api/nutrition/shopping";
const NUTRITION_SHOPPING_UNTIL = "nutritionShoppingDays";
const NUTRITION_SHOPPING_DAYS = 3;
let nutritionShoppingReads = 0;
let nutritionShoppingList = null;

// The days ahead the list reaches, the last choice on this device.
function nutritionShoppingDays() {
  try {
    const stored = localStorage.getItem(NUTRITION_SHOPPING_UNTIL);
    const days = Number(stored);
    if (stored !== null && Number.isInteger(days) && days >= 0 && days <= NUTRITION_DRAFT_DAYS) return days;
  } catch { /* storage may be blocked */ }
  return NUTRITION_SHOPPING_DAYS;
}

const nutritionShoppingPath = (days) => `${NUTRITION_SHOPPING}?until=${addDateKey(todayIso(), days)}`;

function nutritionShoppingRows(list) {
  return [...list.items, ...list.without_product];
}

function nutritionShoppingCount(button, list) {
  button.hidden = !list || !nutritionShoppingRows(list).length;
  button.textContent = `Einkaufsliste (${list?.open ?? 0})`;
}

async function renderNutritionShopping(day) {
  const button = document.querySelector("#nutritionShopping");
  if (!button) return;
  const read = ++nutritionShoppingReads;
  let list = null;
  if (day >= todayIso() && day <= addDateKey(todayIso(), NUTRITION_DRAFT_DAYS)) {
    const epoch = viewCacheEpoch;
    const path = nutritionShoppingPath(nutritionShoppingDays());
    try {
      list = await api(path);
      rememberViewCache(path, list, epoch);
    } catch { list = readViewCache(path); }
  }
  if (read !== nutritionShoppingReads) return;
  nutritionShoppingList = list;
  nutritionShoppingCount(button, list);
}

// "900 g", "2 Packungen", "3 Portionen" for a row's total.
function nutritionShoppingAmount(item) {
  const number = AppFormat.number(item.amount, { digits: Number.isInteger(item.amount) ? 0 : 1 });
  if (item.unit === "package") return `${number} ${item.amount === 1 ? "Packung" : "Packungen"}`;
  if (item.unit === "portion") return `${number} ${item.amount === 1 ? "Portion" : "Portionen"}`;
  return `${number} ${item.unit}`;
}

function nutritionShoppingPacks(packages, size) {
  if (!packages || !size) return "";
  return `${packages} ${packages === 1 ? "Packung" : "Packungen"} (à ${AppFormat.number(size.amount, { digits: 0 })} ${size.unit})`;
}

// A row bought for less than is planned now shows only what is still to buy and, below, what was bought (#5002).
function nutritionShoppingRow(item, onCheck) {
  const box = h("input", { type: "checkbox", checked: item.checked });
  box.addEventListener("change", () => onCheck(item, box.checked));
  const partial = item.bought != null && !item.checked;
  const shown = partial ? { unit: item.unit, amount: item.open_amount } : item;
  const lead = partial ? "noch " : "";
  const detail = [item.amount === undefined ? "" : lead + nutritionShoppingAmount(shown), nutritionShoppingPacks(partial ? item.open_packages : item.packages, item.package_size)].filter(Boolean).join(" · ");
  const bought = partial ? `${nutritionShoppingAmount({ unit: item.unit, amount: item.bought })} gekauft, ${nutritionShoppingAmount(item)} geplant` : "";
  return h("li", "shop-row" + (item.checked ? " is-done" : ""),
    h("label", null, box, h("span", null, h("strong", null, item.name), detail ? h("small", null, detail) : null, h("small", null, `aus ${item.meals} ${item.meals === 1 ? "Mahlzeit" : "Mahlzeiten"}`), bought ? h("small", null, bought) : null)));
}

// The whole packages bought of a checked row less its planned total, when above 0 (`_leftovers` on the server).
function nutritionShoppingLeftover(item) {
  const size = item.package_size?.amount;
  if (!item.checked || !size || item.bought == null) return null;
  const amount = Math.round((Math.ceil(item.bought / size - 1e-9) * size - item.amount) * 10) / 10;
  return amount > 0 ? { key: item.key, name: item.name, amount, unit: item.unit } : null;
}

async function openNutritionShopping() {
  let list = nutritionShoppingList;
  if (!list) return;
  let days = nutritionShoppingDays();
  const items = h("ul", "shop-list");
  const without = h("ul", "shop-list");
  const heading = h("h3", null, "Ohne Produkt");
  const rest = h("ul", "shop-list");
  const restHeading = h("h3", null, "Packungsreste");
  const info = h("p", "tab-sync-detail");
  const until = h("fieldset", "chip-field", h("legend", null, "Bis"), h("div", "chip-group", Array.from({ length: NUTRITION_DRAFT_DAYS + 1 }, (_, ahead) =>
    h("label", "chip", h("input", { type: "radio", name: "shopping_until", value: String(ahead), checked: ahead === days }), h("span", null, nutritionRaceDay(addDateKey(todayIso(), ahead), true))))));
  const ui = nutritionTemplateDialog("Einkaufsliste", [info, until, items, heading, without, restHeading, rest]);
  ui.dialog.querySelector(".dialog-actions button").textContent = "Schließen";
  const draw = () => {
    // Open rows first, checked ones below, struck through.
    const order = (rows) => [...rows.filter((row) => !row.checked), ...rows.filter((row) => row.checked)];
    info.textContent = `Entwürfe von heute bis ${nutritionPotDay(list.end)}`;
    items.replaceChildren(...order(list.items).map((item) => nutritionShoppingRow(item, check)));
    without.replaceChildren(...order(list.without_product).map((item) => nutritionShoppingRow(item, check)));
    heading.hidden = without.hidden = !list.without_product.length;
    // What the whole packages of a checked row leave over, as the server's `leftovers` count it, so a check made
    // offline shows its remainder at once and a row opened offline takes its remainder along.
    const left = list.items.map(nutritionShoppingLeftover).filter(Boolean);
    rest.replaceChildren(...left.map((found) => h("li", "shop-row", h("span", null, h("strong", null, found.name), h("small", null, `${nutritionShoppingAmount(found)} übrig`)))));
    restHeading.hidden = rest.hidden = !left.length;
    list.open = nutritionShoppingRows(list).filter((row) => !row.checked).length;
    nutritionShoppingCount(document.querySelector("#nutritionShopping"), list);
    rememberViewCache(nutritionShoppingPath(days), list, viewCacheEpoch);
  };
  async function check(item, checked) {
    const before = { ...item };
    Object.assign(item, { checked, bought: checked ? item.amount ?? null : null, open_amount: checked ? 0 : item.amount, open_packages: checked ? 0 : item.packages });
    draw();
    try {
      const answer = await saveOwnEntry({ kind: "shopping-check", method: "PUT", path: `${NUTRITION_SHOPPING}/check`, payload: { key: item.key, checked, until: list.end }, label: `„${item.name}“ ${checked ? "abgehakt" : "wieder offen"}` });
      // Online, the server's list (its amounts bought and package remainders) replaces the shown one.
      if (answer?.items) nutritionShoppingList = list = answer;
    } catch (error) {
      Object.assign(item, before);
      if (!isSessionEndedError(error)) ui.status.textContent = error.message;
    }
    draw();
  }
  // A new "Bis" reads the list again (offline: the one last read for that day, else the old range stays).
  until.addEventListener("change", async (event) => {
    const chosen = Number(event.target.value);
    const path = nutritionShoppingPath(chosen);
    const epoch = viewCacheEpoch;
    let next = null;
    try {
      next = await api(path);
      rememberViewCache(path, next, epoch);
    } catch (error) {
      next = readViewCache(path);
      if (!next) {
        if (!isSessionEndedError(error)) ui.status.textContent = error.message;
        until.querySelector(`input[value="${days}"]`).checked = true;
        return;
      }
    }
    ui.status.textContent = "";
    days = chosen;
    try { localStorage.setItem(NUTRITION_SHOPPING_UNTIL, String(days)); } catch { /* storage may be blocked */ }
    nutritionShoppingList = list = next;
    draw();
  });
  draw();
  showAccessibleDialog(ui.dialog);
}

document.querySelector("#nutritionShopping")?.addEventListener("click", () => void openNutritionShopping());
document.querySelector("#nutritionAddMeal")?.addEventListener("click", () => void openNutritionAddMeal());
document.querySelector("#nutritionAddDraft")?.addEventListener("click", () => void openNutritionAddMeal(true));
document.addEventListener("app:route-rendered", () => { if (state.route === "nutrition/products") void loadNutritionTemplates(); });
