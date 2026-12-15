const $ = (selector) => document.querySelector(selector);
const APPEARANCE_KEY = "intervals-coach-appearance";
const SYNC_POLL_ACTIVE_MS = 1_500;
const SYNC_POLL_IDLE_MS = 60_000;
const SYNC_POLL_RETRY_MS = 5_000;
let mobileViewportFrame = null;

if ("scrollRestoration" in globalThis.history) globalThis.history.scrollRestoration = "manual";

// Rows carry the provider id from the payload; display labels are never compared.
function isPreferredSource(item, preferredProvider) {
  return !!item && item.source_provider === preferredProvider;
}

function applyAppearance(appearance = "system") {
  const selected = ["system", "light", "dark"].includes(appearance) ? appearance : "system";
  let resolved = selected;
  if (selected === "system") resolved = globalThis.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
  document.documentElement.dataset.theme = resolved;
  const themeColor = $("meta[name='theme-color']");
  if (themeColor) themeColor.content = resolved === "light" ? "#f4f5f6" : "#0c0d0f";
  const choice = $(`#appearanceSelect input[value="${selected}"]`);
  if (choice) choice.checked = true;
  return selected;
}

function loadAppearance() {
  let appearance = "system";
  try { appearance = localStorage.getItem(APPEARANCE_KEY) || "system"; } catch { }
  return applyAppearance(appearance);
}

loadAppearance();
globalThis.matchMedia?.("(prefers-color-scheme: light)").addEventListener?.("change", () => {
  let appearance = "system";
  try { appearance = localStorage.getItem(APPEARANCE_KEY) || "system"; } catch { }
  if (appearance === "system") applyAppearance(appearance);
});

function updateMobileViewportLayout() {
  mobileViewportFrame = null;
  const viewport = globalThis.visualViewport;
  // Some embedded browsers resize layoutViewport before visualViewport: use the smaller measurement.
  const viewportHeight = Math.max(1, Math.round(viewport ? Math.min(viewport.height, globalThis.innerHeight) : globalThis.innerHeight));
  document.documentElement.style.setProperty("--app-viewport-height", `${viewportHeight}px`);
}

function scheduleMobileViewportLayout() {
  if (mobileViewportFrame !== null) return;
  mobileViewportFrame = requestAnimationFrame(updateMobileViewportLayout);
}

function ensureRouteData(route = state.route) {
  if (!state.data) return;
  refreshOpenProviderChecks();
}

// The period of the body history is remembered on this device across reloads; it keeps its own
// default until the athlete chooses (athlete decision, #3929 A-11).
const ANALYSIS_PERIOD_KEYS = new Set(["28d", "91d", "182d", "365d"]);
const ANALYSIS_PERIOD_STORE = "analysisPeriods";

function storedAnalysisPeriod(tab, fallback) {
  try {
    const value = JSON.parse(localStorage.getItem(ANALYSIS_PERIOD_STORE) || "{}")[tab];
    return ANALYSIS_PERIOD_KEYS.has(value) ? value : fallback;
  } catch { return fallback; }
}

function rememberAnalysisPeriod(tab, key) {
  try {
    const stored = JSON.parse(localStorage.getItem(ANALYSIS_PERIOD_STORE) || "{}");
    localStorage.setItem(ANALYSIS_PERIOD_STORE, JSON.stringify({ ...stored, [tab]: key }));
  } catch { /* storage may be blocked */ }
}

// Connection cards and the profile sections start collapsed on every visit to their
// segment (#2301, #2262),
// but stay as they are when the shown segment is navigated to again (re-login, active segment link).
let shownMoreSegment = null;

function renderActiveRoute(mainRoute, panelRoute) {
  const moreSegment = mainRoute === "more" ? AppRouter.moreSegmentFromRoute(panelRoute) : null;
  if (moreSegment && moreSegment !== shownMoreSegment) {
    document.querySelectorAll(".connection-card[open], #profilePanel details.profile-section[open]").forEach((card) => { card.open = false; });
  }
  shownMoreSegment = moreSegment;
  document.dispatchEvent(new CustomEvent("app:route-rendered", { detail: { route: mainRoute } }));
  AppNutrition.handleRoute(panelRoute);
  if (mainRoute === "more") AppViews.renderMoreSegments(AppRouter.moreSegmentFromRoute(panelRoute));
  if (mainRoute === "nutrition") { renderNutritionSegments(panelRoute); if (state.data) { if (panelRoute === "nutrition/products") { void reloadNutritionProducts(); void pollNutritionRefreshAll(); } else void loadNutrition(); } }
  if (state.data && mainRoute === "more") void loadLogs();
}

function restoreRouteScroll() {
  requestAnimationFrame(() => globalThis.scrollTo({ top: 0, behavior: "auto" }));
}

const SESSION_ENDED_MESSAGE = "Die Sitzung ist abgelaufen. Bitte erneut anmelden.";

// Marks the abort raised when the session ended mid-request; the login dialog already says so.
function sessionEndedError() {
  return Object.assign(new DOMException(SESSION_ENDED_MESSAGE, "AbortError"), { sessionEnded: true });
}

function isSessionEndedError(error) {
  return error?.sessionEnded === true;
}


function hideToast() {
  const node = $("#toast");
  clearTimeout(toast.timer);
  node.className = "toast";
  const close = node.querySelector(".toast-close");
  if (close) close.inert = true;
}

function toast(message, error = false) {
  if (message === SESSION_ENDED_MESSAGE) return;
  const node = $("#toast");
  const text = document.createElement("span");
  text.textContent = message;
  node.replaceChildren(text);
  if (error) {
    const close = document.createElement("button");
    close.type = "button";
    close.className = "toast-close";
    close.setAttribute("aria-label", "Meldung schließen");
    close.textContent = "✕";
    close.addEventListener("click", hideToast);
    node.append(close);
  }
  toast.shownAt = Date.now();
  node.setAttribute("role", error ? "alert" : "status");
  node.setAttribute("aria-live", error ? "assertive" : "polite");
  node.className = `toast show${error ? " error" : ""}`;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(hideToast, error ? 8000 : 3000);
}

function makeScrollRegionFocusable(element, label) {
  element.tabIndex = 0;
  element.setAttribute("role", "region");
  element.setAttribute("aria-label", label);
  return element;
}


// Before this start has a profile, the zone of the last render applies (#5049), never the browser's.
function todayIso() { return timezoneDateKey(state.data?.profile ? state.data.profile.timezone : rememberedTimezone(), new Date()); }



function formatTime(value) {
  if (!value) return "Noch nicht aktualisiert";
  return AppFormat.dateTime(value, { timeZone: state.data?.profile?.timezone }) ?? "unbekannt";
}


function hasUnsavedChanges() {
  return state.profileDirty;
}


function setDirtyIndicator(id, dirty) {
  const indicator = $(`#${id}`);
  if (indicator) indicator.hidden = !dirty;
}


async function confirmDiscardDraft(isDirty) {
  return !isDirty || Boolean(await requestConfirmation("Deine Eingaben auf dieser Seite gehen verloren.", { title: "Änderungen verwerfen?", danger: true, confirmLabel: "Verwerfen" }));
}


async function confirmDiscardChanges() {
  return confirmDiscardDraft(hasUnsavedChanges());
}


function discardUnsavedChanges() {
  state.profileDirty = false;
  if (state.data) render(state.data);
}


function renderStatus(data) {
  const error = data.sync?.last_error;
  const onMore = AppRouter.baseRoute() === "more";
  // The Mehr views show their problems on the cards themselves.
  updateStatusSources({
    loading: null,
    load_failure: null,
    sync_error: error && !onMore ? { level: "critical", title: "Synchronisierung benötigt Aufmerksamkeit", detail: error } : null,
  });
}


function dateLabel(value) {
  if (!value) return "—";
  return AppFormat.date(value, { timeZone: state.data?.profile?.timezone }) ?? String(value).slice(0, 10);
}


function distanceLabel(value) {
  return AppFormat.distance(value);
}


function formatDuration(seconds) {
  return AppFormat.clock(seconds);
}


function formatWhole(value) {
  return AppFormat.number(Math.round(Number(value)), { digits: 0 }) ?? String(value);
}


function formatPace(seconds) {
  if (seconds == null || Number.isNaN(Number(seconds))) return null;
  return AppFormat.pace(seconds);
}


async function api(path, options = {}) {
  const generation = state.sessionGeneration;
  const result = await globalThis.AppApi.request(path, options, () => {
    if (generation === state.sessionGeneration) showLogin();
  });
  if (generation !== state.sessionGeneration) throw sessionEndedError();
  // A response clears a server-unreachable notice; while the browser reports offline the notice stays.
  renderConnectivityStatus();
  return result;
}


async function downloadRequest(path, fallback, timeoutMs = 25_000) {
  const timeoutMessage = timeoutMs > 25_000
    ? "Der Download konnte nicht innerhalb von zwei Minuten bestätigt werden."
    : "Der Server antwortet nicht innerhalb von 25 Sekunden.";
  const generation = state.sessionGeneration;
  return globalThis.AppApi.download(path, { fallback, signal: undefined, timeoutMessage, timeoutMs }, () => {
    if (generation === state.sessionGeneration) showLogin();
  });
}

