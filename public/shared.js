const $ = (selector) => document.querySelector(selector);
const QUICK_TEMPLATES_INACTIVITY_MS = 6 * 60 * 60 * 1000;
const LAST_PWA_ACTIVITY_KEY = "intervals-coach-last-pwa-activity";
const APPEARANCE_KEY = "intervals-coach-appearance";
const SYNC_POLL_ACTIVE_MS = 1_500;
const SYNC_POLL_IDLE_MS = 60_000;
const SYNC_POLL_RETRY_MS = 5_000;
let mobileViewportFrame = null;
const mobileViewportBaselines = { portrait: 0, landscape: 0 };
let mobileViewportInputWasFocused = false;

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

function hasTouchFirstInput() {
  return Boolean(globalThis.navigator?.maxTouchPoints > 0
    && globalThis.matchMedia?.("(pointer: coarse)").matches);
}

function shouldRestoreChatInputFocus() {
  return Boolean(globalThis.matchMedia?.("(hover: hover) and (pointer: fine)").matches);
}

function updateMobileViewportLayout() {
  mobileViewportFrame = null;
  const viewport = globalThis.visualViewport;
  // Playwright and some embedded browsers resize layoutViewport before
  // visualViewport. Use the smaller measurement so keyboard detection does
  // not miss a real visible-area reduction during that transition.
  const viewportHeight = Math.max(1, Math.round(viewport ? Math.min(viewport.height, globalThis.innerHeight) : globalThis.innerHeight));
  const viewportWidth = Math.max(1, Math.round(viewport?.width || globalThis.innerWidth));
  document.documentElement.style.setProperty("--app-viewport-height", `${viewportHeight}px`);
  const input = $("#messageInput");
  const inputFocused = document.activeElement === input;
  const screenOrientation = globalThis.screen?.orientation?.type || "";
  let orientation;
  if (screenOrientation) {
    orientation = screenOrientation.startsWith("landscape") ? "landscape" : "portrait";
  } else {
    orientation = (globalThis.screen?.width || viewportWidth) > (globalThis.screen?.height || viewportHeight) ? "landscape" : "portrait";
  }
  // A viewport resize can transiently blur the input in mobile emulation even
  // though the keyboard interaction is still active. Preserve the previous
  // baseline for that transition so the next focused measurement detects it.
  if (!mobileViewportBaselines[orientation] || (!inputFocused && !mobileViewportInputWasFocused)) {
    mobileViewportBaselines[orientation] = viewportHeight;
  }
  const keyboardOpen = hasTouchFirstInput()
    && inputFocused
    && mobileViewportBaselines[orientation] - viewportHeight >= 100;
  mobileViewportInputWasFocused = inputFocused;
  document.documentElement.classList.toggle("chat-keyboard-open", keyboardOpen);
  if (keyboardOpen && $("#chatPanel")?.classList.contains("active")) {
    const composer = $("#chatForm");
    const viewportTop = Math.round(viewport?.offsetTop || 0);
    const viewportBottom = viewportTop + viewportHeight;
    const bounds = composer?.getBoundingClientRect();
    if (bounds && (bounds.top < viewportTop || bounds.bottom > viewportBottom)) {
      composer.scrollIntoView({ block: "nearest", behavior: "auto" });
    }
  }
  updateChatComposerVisibility();
}

function scheduleMobileViewportLayout() {
  if (mobileViewportFrame !== null) return;
  mobileViewportFrame = requestAnimationFrame(updateMobileViewportLayout);
}

function currentPlanLoadAreas() {
  const areas = new Set(["chat", "performance", "feedback", "profile", "weather"]);
  const route = AppRouter.baseRoute();
  if (route === "plan") {
    areas.add("plan");
    areas.add("library");
  }
  return [...areas];
}

function ensureRouteData(route = state.route) {
  if (!state.data) return;
  const requested = [];
  const panelRoute = AppRouter.baseRoute(route);
  // Skip areas an earlier request is already loading, such as the startup load.
  if (panelRoute === "plan") requested.push(...["plan", "library"].filter((area) => !state.loadedAreas.has(area) && !areaLoading(area)));
  if (requested.length) load("/api/bootstrap?local=1", requested);
  if (route === "more/equipment") void renderTrainingRecords({ background: true });
  refreshOpenProviderChecks();
  if (ANALYSIS_PERFORMANCE_ROUTES.has(route)) {
    void renderCyclingPowerProfile();
  }
  if (route === "analysis/strength") void renderStrengthAnalysis();
  if (route === "analysis/load") void renderBlockReview();
}

// The period of each analysis tab is remembered on this device across reloads; a tab keeps its own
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

// Connection and equipment cards and the profile sections start collapsed on every visit to their
// segment (#2301, #2302, #2262),
// but stay as they are when the shown segment is navigated to again (re-login, active segment link).
let shownMoreSegment = null;

// The new-threshold notification's link names the sport; the hash is replaced only after the render (#4135).
function openOfferSportFromHash() {
  const sport = /^#more\/profile\/(run|ride)$/i.exec(globalThis.location.hash)?.[1].toLowerCase();
  if (!sport) return;
  showZoneSport(sport);
  $("#zoneSettings").open = true;
}

function renderActiveRoute(mainRoute, panelRoute) {
  const moreSegment = mainRoute === "more" ? AppRouter.moreSegmentFromRoute(panelRoute) : null;
  if (moreSegment && moreSegment !== shownMoreSegment) {
    document.querySelectorAll(".connection-card[open], #equipmentItems details[open], #profilePanel details.profile-section[open]").forEach((card) => { card.open = false; });
    // An equipment form belongs to its visit too; a form left open would hold back every refresh (#2879).
    document.querySelectorAll("#equipmentItems .equipment-form").forEach((form) => { form.hidden = true; });
    document.querySelectorAll("#equipmentItems [aria-expanded='true']").forEach((toggle) => toggle.setAttribute("aria-expanded", "false"));
    // A maintenance receipt belongs to its visit, like the open cards.
    document.querySelector("#equipmentItems > .maintenance-receipt")?.remove();
    // So does a default-equipment status, which a background refresh keeps within a visit.
    document.querySelectorAll("#equipmentItems .equipment-rule-status").forEach((status) => status.replaceChildren());
  }
  shownMoreSegment = moreSegment;
  openOfferSportFromHash();
  document.dispatchEvent(new CustomEvent("app:route-rendered", { detail: { route: mainRoute } }));
  AppNutrition.handleRoute(panelRoute);
  if (mainRoute === "analysis") renderAnalysisSegments(panelRoute);
  if (mainRoute === "more") AppViews.renderMoreSegments(AppRouter.moreSegmentFromRoute(panelRoute));
  if (mainRoute === "plan") {
    const planSegment = AppRouter.planSegmentFromRoute(panelRoute);
    AppState.setPlanSegment(planSegment);
    AppViews.renderPlanSegments(planSegment);
  }
  if (mainRoute === "nutrition") { renderNutritionSegments(panelRoute); if (state.data) { if (panelRoute === "nutrition/products") { void reloadNutritionProducts(); void pollNutritionRefreshAll(); } else void loadNutrition(); } }
  // The Coach context loads when its section opens, not with every Mehr route (#3936 M-07).
  if (state.data && mainRoute === "more") void loadLogs();
}

function restoreRouteScroll(mainRoute, returningToChat, shouldFocusPlannedToday) {
  if (mainRoute === "coach") {
    if (returningToChat) resetChatWindowScrollAnchor();
    // A reader who scrolled away before leaving returns to their position, not to the reply start.
    if (!state.chatFollowLatest) state.chatResponseScrollPending = false;
    if (state.chatResponseScrollPending) scrollChatToResponseStart();
    else if (state.chatInitialScrollPending || state.chatCacheSyncing) scrollChatToLatest();
    // A reader who followed the newest message returns to it: the stored position predates
    // a composer that grew meanwhile, such as with the quick messages (#3862).
    else if (!returningToChat || state.chatFollowLatest || !restoreChatScrollPosition()) scrollChatToLatest();
    if (state.chatProposalRefreshPending) void refreshChatProposalsInBackground(state.chatContentVersion);
    return;
  }
  requestAnimationFrame(() => {
    if (!shouldFocusPlannedToday || !focusPlannedToday()) globalThis.scrollTo({ top: 0, behavior: "auto" });
  });
}

function readLastPwaActivity() {
  try {
    const value = Number(localStorage.getItem(LAST_PWA_ACTIVITY_KEY));
    return Number.isFinite(value) && value > 0 ? value : 0;
  } catch {
    // Browsers may deny storage access; the activity marker is optional.
    return 0;
  }
}

function savePwaActivity() {
  try { localStorage.setItem(LAST_PWA_ACTIVITY_KEY, String(Date.now())); } catch { }
}

function notePwaActivity() {
  if (!state.activityTracked) {
    const lastActivity = readLastPwaActivity();
    state.quickTemplatesVisible = Boolean(lastActivity && Date.now() - lastActivity >= QUICK_TEMPLATES_INACTIVITY_MS);
    state.activityTracked = true;
  }
  savePwaActivity();
}

function renderQuickMessageTemplates() {
  const root = $("#quickMessageTemplates");
  const hidden = !state.quickTemplatesVisible || state.busy;
  if (!root || root.hidden === hidden) return;
  root.hidden = hidden;
  // Shown after the jump to the newest message, the taller composer would cover it; a
  // reader following the newest message stays there (#3862). Hiding them covers nothing.
  if (!hidden && state.chatFollowLatest && !state.busy) scrollChatToLatest();
}

function updatePwaActivity() {
  if (!state.data || document.visibilityState !== "visible") return;
  const lastActivity = readLastPwaActivity();
  if (lastActivity && Date.now() - lastActivity >= QUICK_TEMPLATES_INACTIVITY_MS) state.quickTemplatesVisible = true;
  savePwaActivity();
  renderQuickMessageTemplates();
}

const checkPwaReturn = updatePwaActivity;
const handlePwaInteraction = updatePwaActivity;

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


function todayIso() { return timezoneDateKey(state.data?.profile?.timezone, new Date()); }



function formatTime(value) {
  if (!value) return "Noch nicht aktualisiert";
  return AppFormat.dateTime(value, { timeZone: state.data?.profile?.timezone }) ?? "unbekannt";
}


function hasUnsavedChanges({ includeChatDraft = true } = {}) {
  return state.profileDirty
    || (includeChatDraft && (state.chatQueue.length > 0 || state.rejectedMessages.length > 0 || state.chatDraftDirty || Boolean($("#messageInput")?.value.trim())));
}


function setDirtyIndicator(id, dirty) {
  const indicator = $(`#${id}`);
  if (indicator) indicator.hidden = !dirty;
}


async function confirmDiscardDraft(isDirty) {
  return !isDirty || Boolean(await requestConfirmation("Deine Eingaben auf dieser Seite gehen verloren.", { title: "Änderungen verwerfen?", danger: true, confirmLabel: "Verwerfen" }));
}


async function confirmDiscardChanges() {
  return confirmDiscardDraft(hasUnsavedChanges({ includeChatDraft: false }));
}


function discardUnsavedChanges() {
  state.profileDirty = false;
  if (state.data) render(state.data);
}


// The in-app Coach runs only with IN_APP_COACH=on (#4404); while it is off the root carries
// `coach-off`, which hides every Coach surface, and the model key is no notice.
function inAppCoach(data = state.data) {
  return data?.coach?.in_app !== false;
}

function applyCoachSwitch(data) {
  document.documentElement?.classList?.toggle("coach-off", !inAppCoach(data));
  // A Coach route opened before the state arrived gives way once it says the Coach is off.
  const away = { coach: "plan/overview", "more/coach": "more/connections" }[state.route];
  if (!inAppCoach(data) && away) globalThis.AppRouter?.navigate(away, { historyMode: "replace", focus: false }).catch(() => {});
}

function renderStatus(data) {
  const configured = data.configured;
  const openaiStatus = inAppCoach(data) ? data.usage?.status || {} : {};
  const error = data.sync.last_error || data.library_sync?.last_error
    || (openaiStatus.state === "error" ? openaiStatus.message : null);
  const activePanel = document.querySelector(".nav-item.active")?.dataset.panel || "chatPanel";
  const connections = { href: "#more/connections", label: "Anbindungen" };
  const modelKeyMissing = (provider, action) => provider === "anthropic"
    ? { level: "critical", title: "Anthropic-API-Schlüssel fehlt", action: { ...action, connection: "anthropic" } }
    : { level: "critical", title: "OpenAI-API-Schlüssel (Server) fehlt", action: { ...action, connection: "openai" } };
  // The OpenAI key is read from the server environment only. Intervals.icu only receives workouts: its
  // missing key is no notice (the first-run list in the Coach names the steps that matter, #3936 G-13).
  // The Mehr tab shows its problems on the cards themselves.
  renderZoneSummary(data.threshold_warnings);
  updateStatusSources({
    loading: null,
    load_failure: null,
    openai: !inAppCoach(data) || (configured.coach ?? configured.openai) ? null : modelKeyMissing(data.model?.provider, connections),
    coach_error: error && activePanel !== "settingsPanel" ? { level: "critical", title: "Coach benötigt Aufmerksamkeit", detail: error } : null,
    thresholds: thresholdStatusItem(data.threshold_warnings),
  });
  // Due equipment joins the strip once the browser is idle (#2809).
  globalThis.refreshEquipmentNotice?.();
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

// The plan checks' notes on a receipt: the Coach's answer and every planning receipt of the UI (#4404 G4).
// One entry per known finding and severity, its dates merged (#2617); a
// distribution note covers a week, named by its first planned day. The Coach's
// receipt names the severity; a planning route returns the finding itself, whose
// severity is in its evidence and an accepted blocking finding is a warning.
function groupPlanNotes(planNotes, labels) {
  const groups = new Map();
  for (const note of Array.isArray(planNotes) ? planNotes : []) {
    if (!labels[note?.code]) continue;
    const severity = note.severity || (note.blocking === true || note.evidence?.severity === "warning" ? "warning" : "notice");
    const key = `${note.code}|${severity}`;
    if (!groups.has(key)) groups.set(key, { code: note.code, severity, days: [] });
    const days = Array.isArray(note.dates) ? note.dates : [];
    groups.get(key).days.push(...(note.code === "intensity_distribution" ? days.slice(0, 1) : days));
  }
  return groups.values();
}

const PLAN_NOTE_SHORT_DATE = new Intl.DateTimeFormat("de-DE", { day: "2-digit", month: "2-digit", timeZone: "UTC" });
let planNoteInfoId = 0;

// `compact` is the Plan-Prüfung card: one line per finding, short dates, the basis behind an info button.
function appendPlanNotes(node, planNotes, { compact = false } = {}) {
  const planNoteLabels = {
    run_spike: ["Laufsprung", "Beobachtungsstudie, mittlere Evidenz"],
    load_spike: ["Lastsprung", "Aus Distanzstudien übertragen, nicht direkt validiert"],
    weekly_load_rise: ["Wochenlast steigt", "Planungskonvention: gegen die höchste der letzten 4 Wochen"],
    lighter_week_missing: ["Keine leichtere Woche", "Praxisregel: alle 3 bis 4 Wochen eine leichtere Woche"],
    load_unknown: ["Last unbekannt", "Aus Distanzstudien übertragen, nicht direkt validiert"],
    back_to_back_hard: ["Harte Tage in Folge", "Praxisbasiert"],
    strength_hard_same_day: ["Kraft und harte Einheit", "Begrenzte Evidenz"],
    missing_taper: ["Wettkampf-Taper", "Starke Evidenz; Schwelle lokal gewählt"],
    illness_hard: ["Belastung bei Krankheit", "Medizinische Vorsicht"],
    intensity_distribution: ["Intensitätsverteilung", "Praxisbasierte Referenzbereiche"],
    leg_strength_before_key_session: ["Beinkraft vor Schlüsseleinheit", "Begrenzte Evidenz"],
    leg_strength_frequency: ["Beinkraft pro Woche", "Rønnestad & Mujika 2014, Blagrove 2018; Schwellen praxisbasiert"],
    calendar_load: ["Kalender und Einheit", "Terminüberschneidung oder stark belegter Tag"],
    all_day_event: ["Ganztägiger Termin", "Kalender; weicher Hinweis"],
    template_scaled: ["Vorlage skaliert", "Deine Regel: eine Variante ändert nur Last und Intensität"],
    complaint_recurring: ["Wiederkehrende Beschwerden", "Deine Check-ins; Schwellen sind Produktregeln, keine medizinischen Grenzen"],
  };
  for (const { code, severity, days } of groupPlanNotes(planNotes, planNoteLabels)) {
    const label = planNoteLabels[code];
    // A distribution note covers a week, named by its Monday like every week in the app.
    const isos = [...new Set(days.map((day) => (code === "intensity_distribution" ? weekMonday(day) : day)).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    const dates = isos.map(compact ? shortPlanNoteDay : (day) => AppFormat.date(day)).filter(Boolean);
    const when = planNoteWhen(code, dates);
    const className = `message-plan-note${severity === "warning" ? " is-warning" : ""}`;
    if (compact) node.append(compactPlanNote(className, severity === "warning", label, when));
    else node.append(h("span", className, `${severity === "warning" ? "Warnung" : "Hinweis"}: ${label[0]}${when} (${label[1]}).`));
  }
}

function planNoteWhen(code, dates) {
  if (!dates.length) return "";
  if (code !== "intensity_distribution") return ` am ${dates.join(", ")}`;
  return ` in ${dates.length > 1 ? "den Wochen" : "der Woche"} ab ${dates.join(", ")}`;
}

const shortPlanNoteDay =(day) => PLAN_NOTE_SHORT_DATE.format(new Date(`${day}T00:00:00Z`));

function compactPlanNote(className, warning, label, when) {
  const button = h("button", { className: "analysis-legend-info analysis-info-icon", type: "button", "aria-label": `${label[0]}: Grundlage` }, "i");
  const info = h("div", { className: "analysis-info-tooltip", id: `plan-note-info-${++planNoteInfoId}` }, label[1]);
  bindAnalysisPopover(button, info);
  return h("span", `${className} is-compact`, warning ? "Warnung: " : "", `${label[0]}${when}`, button, info);
}

// The Monday of an ISO day's week, as an ISO day (empty for an unreadable day).
function weekMonday(iso) {
  const day = new Date(`${String(iso).slice(0, 10)}T12:00:00Z`);
  if (Number.isNaN(day.getTime())) return "";
  day.setUTCDate(day.getUTCDate() - ((day.getUTCDay() + 6) % 7));
  return day.toISOString().slice(0, 10);
}
