// One element builder (#2111): props is a class name or an object of properties
// (`aria-*`/`data-*` become attributes, `dataset` merges); children are nodes or text,
// arrays are flattened, and null, undefined, false and empty text are skipped.
function h(tag, props = null, ...children) {
  const element = document.createElement(tag);
  const entries = typeof props === "string" ? [["className", props || null]] : Object.entries(props || {});
  for (const [key, value] of entries) {
    if (value == null) continue;
    // A style object sets each property, as dataset does: assigned whole, a browser would drop it
    // (#3596); style text stays a plain assignment.
    if (["dataset", "style"].includes(key) && typeof value === "object") Object.assign(element[key], value);
    else if (key.includes("-")) element.setAttribute(key, String(value));
    else element[key] = value;
  }
  for (const child of children.flat()) if (![null, undefined, false, ""].includes(child)) element.append(typeof child === "object" ? child : String(child));
  return element;
}

// A button that sends a write shows the spinner and "Speichert…", is aria-busy and disabled
// until the answer arrives, so a second press does nothing (#4268); false restores its content.
const savingButtonContent = new WeakMap();

function setSaving(button, busy, label = button?.classList.contains("message-action") ? "" : "Speichert…") {
  if (!button) return;
  if (busy && !savingButtonContent.has(button)) {
    savingButtonContent.set(button, [...button.childNodes]);
    button.replaceChildren(h("span", { className: "button-spinner", "aria-hidden": "true" }), ...(label ? [h("span", null, label)] : []));
  } else if (!busy && savingButtonContent.has(button)) {
    button.replaceChildren(...savingButtonContent.get(button));
    savingButtonContent.delete(button);
  }
  button.disabled = busy;
  button.classList.toggle("is-loading", busy);
  if (busy) button.setAttribute("aria-busy", "true");
  else button.removeAttribute("aria-busy");
}

// A save the browser refuses says why (#4450), in every form of the app: the first invalid field takes focus (its
// collapsed row opens) and its message stays in the form's status line, or in one next to its save button, after the
// browser's bubble is gone; the next input clears it.
document.addEventListener("invalid", (event) => {
  const field = event.target;
  const form = field.form;
  if (!form || field !== [...form.elements].find((control) => !control.validity.valid)) return;
  const actions = [...form.elements].find((control) => control.type === "submit")?.parentElement;
  const note = actions?.nextElementSibling;
  const status = [...form.querySelectorAll("output.tab-sync-detail[aria-live]")].pop()
    || (note?.matches("output.tab-sync-detail") ? note : actions?.insertAdjacentElement("afterend", h("output", { className: "tab-sync-detail", "aria-live": "polite" })));
  if (status) {
    const label = field.getAttribute("aria-label") || field.labels?.[0]?.firstChild?.textContent?.trim();
    status.textContent = [label, field.validationMessage].filter(Boolean).join(": ");
    status.dataset.invalid = status.textContent;
  }
  const row = field.closest("details");
  if (row) row.open = true;
  field.scrollIntoView({ block: "center" });
  field.focus({ preventScroll: true });
}, true);
document.addEventListener("input", () => {
  for (const status of document.querySelectorAll("output[data-invalid]")) {
    if (status.textContent === status.dataset.invalid) status.textContent = "";
    delete status.dataset.invalid;
  }
});
// On a touch screen a press on a dialog's save keeps the focus on the field being typed in, so the soft keyboard
// stays and the layout does not move under the finger before the click (#4450).
document.addEventListener("mousedown", (event) => {
  if (matchMedia("(pointer: coarse)").matches && event.target.closest?.("dialog button[type=submit], dialog .push-button") && document.activeElement?.matches("input, textarea, select")) event.preventDefault();
});

const SVG_NS = "http://www.w3.org/2000/svg";

function svgNode(tag, attributes = {}, content = "") {
  const element = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
  element.textContent = content;
  return element;
}

// A data table: column headers get scope=col; a td or th cell is kept, anything else goes into a td.
function table(columns, rows, { className = "", caption = "" } = {}) {
  const head = h("tr", null, ...columns.map((label) => h("th", { scope: "col" }, label)));
  const body = h("tbody", null, ...rows.map((cells) => h("tr", null, ...cells.map((cell) => (["TD", "TH"].includes(cell?.tagName) ? cell : h("td", null, cell))))));
  return h("table", className, caption ? h("caption", null, caption) : null, h("thead", null, head), body);
}

// The icon button of rows and cards (#4279): an icon from the sprite and an accessible name.
function messageActionButton(icon, label) {
  const button = h("button", { type: "button", className: "message-action", "aria-label": label, title: label });
  button.innerHTML = `<svg class="message-action-icon" aria-hidden="true"><use href="#icon-${icon}"></use></svg>`;
  return button;
}

const dialogFocusReturn = new WeakMap();

function showAccessibleDialog(dialog, initialFocus = null) {
  if (!dialog) return;
  const active = document.activeElement;
  dialogFocusReturn.set(dialog, active instanceof HTMLElement && active !== document.body ? active : null);
  if (!dialog.open) dialog.showModal();
  const target = initialFocus || dialog.querySelector("button, input, textarea, select, [tabindex]:not([tabindex='-1'])");
  if (target instanceof HTMLElement) target.focus({ preventScroll: true });
}

function restoreDialogFocus(dialog) {
  const target = dialogFocusReturn.get(dialog);
  dialogFocusReturn.delete(dialog);
  if (target instanceof HTMLElement && target.isConnected && !target.disabled && !target.closest("[hidden]")) {
    target.focus({ preventScroll: true });
  }
}

function createStatusChip(label, status = "") {
  const chip = document.createElement("span");
  chip.className = "status-chip";
  if (status) chip.dataset.status = status;
  chip.textContent = label;
  return chip;
}

// A collapsible block of the diary (#5069): closed until the athlete opens it, and open or closed again on the
// next visit, per block, on this device. The hint on the right keeps its key value visible while it is closed.
const DIARY_FOLD_STORE = "diaryFolds";

function diaryFolds() {
  try { return JSON.parse(localStorage.getItem(DIARY_FOLD_STORE) || "{}"); } catch { return {}; }
}

function diaryFold(key, title, hint, ...content) {
  const summary = h("summary", null, h("span", null, title), hint ? h("small", null, hint) : null);
  const fold = h("details", { className: "analysis-chart-card diary-fold", dataset: { fold: key }, open: diaryFolds()[key] === true }, summary, ...content);
  fold.addEventListener("toggle", () => {
    try { localStorage.setItem(DIARY_FOLD_STORE, JSON.stringify({ ...diaryFolds(), [key]: fold.open })); } catch { /* storage may be blocked */ }
  });
  return fold;
}

function createEmptyState(title, description, action = null) {
  const root = document.createElement("div");
  root.className = "empty-state";
  const heading = document.createElement("strong");
  heading.textContent = title;
  root.append(heading);
  if (description) {
    const copy = document.createElement("span");
    copy.textContent = description;
    root.append(copy);
  }
  if (action) root.append(action);
  return root;
}

// Loading, failed and absent data look different (#1783): a busy line, a warning card
// with one retry action, and a muted "nicht erfasst" value.
const DATA_LOAD_TIMEOUT_MS = 15_000;

function createLoadingState(text) {
  const root = document.createElement("p");
  root.className = "loading-state";
  root.setAttribute("role", "status");
  root.setAttribute("aria-busy", "true");
  root.textContent = text;
  return root;
}

function createErrorState(message, onRetry) {
  const root = document.createElement("div");
  root.className = "error-state";
  root.setAttribute("role", "alert");
  const heading = document.createElement("strong");
  heading.textContent = "Konnte nicht geladen werden.";
  root.append(heading);
  if (message) {
    const copy = document.createElement("span");
    copy.textContent = message;
    root.append(copy);
  }
  const retry = document.createElement("button");
  retry.type = "button";
  retry.className = "secondary-button";
  retry.textContent = "Erneut versuchen";
  retry.addEventListener("click", () => { retry.disabled = true; onRetry(); }, { once: true });
  root.append(retry);
  return root;
}

function markValueMissing(element, text = "nicht erfasst") {
  element.textContent = text;
  element.classList.add("value-missing");
  return element;
}
