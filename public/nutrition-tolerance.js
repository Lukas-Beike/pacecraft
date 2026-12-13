// Gut tolerance of a fuelled session (#4925): three levels and optional symptoms from a fixed list, never free text.
// The Verlauf's fuelling row shows it with a button that opens the dialog; a second card lists it per product.
const NUTRITION_TOLERANCE_PATH = "/api/nutrition/session-tolerance";
const NUTRITION_TOLERANCE_MARKS = { good: "gut vertragen", mild: "leichte Probleme", stopped: "Verpflegung abgebrochen" };
const NUTRITION_TOLERANCE_SYMPTOMS = { nausea: "Übelkeit", stitch: "Seitenstechen", bloating: "Völlegefühl/Blähungen", diarrhoea: "Durchfall/Toilettenpause", reflux: "Aufstoßen/Sodbrennen" };
let nutritionToleranceSession = null;

// "Magen: leichte Probleme · Seitenstechen, Übelkeit", or that nothing is entered yet.
function nutritionToleranceText(tolerance) {
  if (!tolerance) return "Magen: noch nicht eingetragen";
  const symptoms = (tolerance.symptoms || []).map((symptom) => NUTRITION_TOLERANCE_SYMPTOMS[symptom]).filter(Boolean).join(", ");
  return ["Magen: " + (NUTRITION_TOLERANCE_MARKS[tolerance.mark] || "–"), symptoms].filter(Boolean).join(" · ");
}

function nutritionToleranceLine(session) {
  // A row edits with the pencil, never the word (#4279); a first mark is "Eintragen".
  const button = session.tolerance
    ? messageActionButton("edit", "Magen-Eintrag ändern")
    : h("button", { type: "button", className: "secondary-button" }, "Eintragen");
  button.addEventListener("click", () => openNutritionToleranceDialog(session));
  return h("div", "nutrition-fuelling-stomach", h("span", null, nutritionToleranceText(session.tolerance)), button);
}

// The dialog's choices: the level as one chip of three (required), the symptoms as any of five.
function nutritionToleranceChips(tolerance) {
  const chip = (type, name, value, label, checked, required) => h("label", "chip", h("input", { type, name, value, checked, required }), h("span", null, label));
  return [
    Object.entries(NUTRITION_TOLERANCE_MARKS).map(([value, label]) => chip("radio", "mark", value, label, tolerance?.mark === value, true)),
    Object.entries(NUTRITION_TOLERANCE_SYMPTOMS).map(([value, label]) => chip("checkbox", "symptoms", value, label, Boolean(tolerance?.symptoms?.includes(value)), false)),
  ];
}

function nutritionTolerancePayload(activityId, inputs) {
  const picked = inputs.filter((input) => input.checked);
  return {
    garmin_activity_id: activityId,
    mark: picked.find((input) => input.name === "mark")?.value,
    symptoms: picked.filter((input) => input.name === "symptoms").map((input) => input.value),
  };
}

function openNutritionToleranceDialog(session) {
  nutritionToleranceSession = session.id;
  const [marks, symptoms] = nutritionToleranceChips(session.tolerance);
  document.querySelector("#nutritionToleranceTitle").textContent = `Magen · ${nutritionFuellingTitle(session)}`;
  document.querySelector("#nutritionToleranceMark .chip-group").replaceChildren(...marks);
  document.querySelector("#nutritionToleranceSymptoms .chip-group").replaceChildren(...symptoms);
  document.querySelector("#nutritionToleranceStatus").textContent = "";
  setSaving(document.querySelector("#nutritionToleranceSave"), false);
  document.querySelector("#nutritionToleranceDialog").showModal();
}

async function saveNutritionTolerance() {
  const save = document.querySelector("#nutritionToleranceSave");
  const inputs = [...document.querySelectorAll("#nutritionToleranceForm input")];
  setSaving(save, true);
  try {
    const result = await api(NUTRITION_TOLERANCE_PATH, { method: "POST", body: JSON.stringify(nutritionTolerancePayload(nutritionToleranceSession, inputs)) });
    document.querySelector("#nutritionToleranceDialog").close();
    const reload = () => loadNutritionFuelling(() => true, true);
    await reload();
    showNutritionReceipt(document.querySelector("#nutritionFuellingStatus"), "Magen gespeichert.", result.change, reload);
  } catch (error) {
    document.querySelector("#nutritionToleranceStatus").textContent = error.message;
  } finally {
    setSaving(save, false);
  }
}

// "Verträglichkeit pro Produkt": per product eaten during the listed sessions, how many sessions, up to which g/h
// and in how many it was tolerated well. Without a product there is no card.
function nutritionProductsCard(read) {
  const rows = read.products || [];
  if (!rows.length) return null;
  const perHour = (value) => (value == null ? "–" : AppFormat.number(value, { digits: 0 }));
  return h("section", { className: "analysis-chart-card", dataset: { verlaufCard: "products" } },
    verlaufHead("Verträglichkeit pro Produkt", `${read.weeks} Wochen`),
    h("div", "nutrition-week-table", table(["Produkt", "Einheiten", "bis g/h", "gut vertragen"], rows.map((row) => [row.name, String(row.sessions), perHour(row.max_g_per_h), `${row.good} von ${row.sessions}`]))));
}

document.querySelector("#nutritionToleranceForm")?.addEventListener("submit", (event) => { event.preventDefault(); void saveNutritionTolerance(); });
document.querySelector("#nutritionToleranceCancel")?.addEventListener("click", () => document.querySelector("#nutritionToleranceDialog").close());
