const NAV_ROUTES = Object.freeze({
  coach: "chatPanel",
  plan: "workoutsPanel",
  "plan/overview": "workoutsPanel",
  "plan/library": "workoutsPanel",
  "plan/plans": "workoutsPanel",
  "plan/season": "workoutsPanel",
  nutrition: "nutritionPanel",
  "nutrition/diary": "nutritionPanel",
  "nutrition/week": "nutritionPanel",
  "nutrition/products": "nutritionPanel",
  analysis: "dataPanel",
  "analysis/running": "dataPanel",
  "analysis/cycling": "dataPanel",
  "analysis/strength": "dataPanel",
  "analysis/load": "dataPanel",
  "nutrition/body": "nutritionPanel",
  "analysis/recovery": "dataPanel",
  more: "profilePanel",
  "more/connections": "settingsPanel",
  "more/coach": "settingsPanel",
  "more/operations": "settingsPanel",
  "more/app": "settingsPanel",
  "more/profile": "profilePanel",
  "more/equipment": "settingsPanel",
});
// Documentation data (#2132, docs/view-catalogue.md), no runtime use: per route the main API reads (beside
// the start load), the main controls as rendered and the states the view can show; tests check them.
const NAV_VIEWS = (() => {
  const view = (loads, actions, states) => Object.freeze({ loads: Object.freeze(loads), actions: Object.freeze(actions), states: Object.freeze(states) });
  const MORE_READS = ["/api/context-preview", "/api/logs?limit=250"];
  const PLAN_READS = ["/api/plan", "/api/library?limit=100"];
  const PLAN_ACTIONS = ["Kalender aktualisieren"];
  const ANALYSIS_ACTIONS = ["Analyse aktualisieren", "Jetzt abgleichen", "Anbindung einrichten"];
  const ALL_STATES = ["loading", "empty", "error", "notConfigured", "offline"];
  const PERIODS = ["4 Wochen", "3 Monate", "6 Monate", "12 Monate"];
  const ENTRIES = ["loading", "empty", "error", "offline"];
  const sport = view(["/api/performance", "/api/analysis/power-profiles"], ANALYSIS_ACTIONS, ALL_STATES);
  const period = view(["/api/performance"], [...ANALYSIS_ACTIONS, ...PERIODS, "3 Monate anzeigen"], ALL_STATES);
  const overview = view([...PLAN_READS, "/api/briefing", "/api/activities?limit=100", "/api/analysis/week-review"], [...PLAN_ACTIONS, "Woche", "Monat", "Woche synchronisieren", "Verschieben", "Feedback", "Mit Coach besprechen", "Mit Coach besprechen"], ALL_STATES);
  const diary = view(["/api/nutrition/day", "/api/body/energy"], ["Ernährung aktualisieren", "Vorheriger Tag", "Nächster Tag", "Heute", "Mahlzeit bearbeiten", "Mahlzeit löschen", "Als geschätzt markieren", "Markierung entfernen", "Als Mahlzeit speichern", "Rückgängig", "Erneut laden"], ENTRIES);
  const profile = view([...MORE_READS, "/api/profile", "/api/zones"], ["Profil speichern", "Lokal speichern", "Übernehmen"], ["empty", "offline"]);
  const connections = view([...MORE_READS, "/api/providers/connections", "/api/nutrition/yazio/status"], ["Verbindung prüfen", "Mit Garmin anmelden", "Garmin trennen", "Wahoo verbinden", "Synchronisieren", "Speichern", "Entfernen"], ["loading", "error", "notConfigured", "offline"]);
  return Object.freeze({
    coach: view(["/api/chat/history?limit=100"], ["Senden", "Morgen-Check-in", "Analyse & Plan", "Antwort stoppen", "Weitere Nachrichten laden", "Coach fragen"], ALL_STATES),
    plan: overview,
    "plan/overview": overview,
    "plan/library": view(PLAN_READS, [...PLAN_ACTIONS, "Weitere Bibliothekseinheiten laden", "Erneut senden"], ENTRIES),
    "plan/plans": view(PLAN_READS, [...PLAN_ACTIONS, "Erneut senden"], ENTRIES),
    "plan/season": view([...PLAN_READS, "/api/profile"], [...PLAN_ACTIONS, "Erneut laden"], ENTRIES),
    nutrition: diary,
    "nutrition/diary": diary,
    "nutrition/week": view(["/api/nutrition/week"], ["Ernährung aktualisieren", ...PERIODS, "Tageswerte anzeigen"], ENTRIES),
    "nutrition/products": view(["/api/nutrition/products?scope=all", "/api/nutrition/products/refresh-all"], ["Barcode scannen", "Nährwerttabelle fotografieren", "Produkt manuell erfassen", "Suchen", "Alle aktualisieren", "Aufräumen"], ENTRIES),
    analysis: sport,
    "analysis/running": sport,
    "analysis/cycling": sport,
    "analysis/strength": view(["/api/performance", "/api/analysis/strength"], ANALYSIS_ACTIONS, ALL_STATES),
    "analysis/load": view(["/api/performance", "/api/analysis/block-review"], [...ANALYSIS_ACTIONS, ...PERIODS, "3 Monate anzeigen", "8 Wochen", "12 Wochen", "Seit Test"], ALL_STATES),
    "nutrition/body": view(["/api/performance", "/api/body/skinfolds", "/api/body/energy"], ["Ernährung aktualisieren", ...PERIODS, "Gewicht eintragen", "Körperfett eintragen", "Prozent", "Hautfalten", "Speichern", "Löschen", "Abbrechen"], ENTRIES),
    "analysis/recovery": period,
    more: profile,
    "more/connections": connections,
    "more/coach": view(MORE_READS, ["Chat zurücksetzen", "Kontext laden"], ["loading", "error", "offline"]),
    "more/operations": view([...MORE_READS, "/api/privacy/gps"], ["Logs herunterladen", "Daten exportieren", "Lokale Daten löschen", "Backup herunterladen", "Backup wiederherstellen", "Diagnose herunterladen", "Diagnose löschen", "Abmelden"], ENTRIES),
    "more/app": view([...MORE_READS, "/api/push"], ["System", "Hell", "Dunkel", "Benachrichtigungen aktivieren"], ["loading", "offline"]),
    "more/profile": profile,
    "more/equipment": view([...MORE_READS, "/api/analysis/training-records"], ["Fahrrad", "Laufschuhe", "Wartung erledigt", "Rückgängig"], ENTRIES),
  });
})();
const NAV_LINK_ROUTES = Object.freeze({
  coach: "coach",
  plan: "plan",
  nutrition: "nutrition",
  analysis: "analysis",
  more: "more",
});
const DEFAULT_NAV_ROUTE = "coach";
const PLAN_SEGMENTS = Object.freeze(["overview", "library", "plans", "season"]);
const MORE_SEGMENTS = Object.freeze(["profile", "connections", "equipment", "coach", "app", "operations"]);

globalThis.AppNavigation = Object.freeze({
  routes: NAV_ROUTES,
  views: NAV_VIEWS,
  linkRoutes: NAV_LINK_ROUTES,
  defaultRoute: DEFAULT_NAV_ROUTE,
  planSegments: PLAN_SEGMENTS,
  moreSegments: MORE_SEGMENTS,
});

globalThis.AppRouter = (() => {
  const { routes, linkRoutes, planSegments, moreSegments } = AppNavigation;
  // While the in-app Coach is off (`coach-off` on the root once the state says so, #4404) its
  // routes open the Kalender and the connections instead. Before the state arrives the root
  // class only hides the Coach; the route waits for the state (shared.js applyCoachSwitch).
  const COACH_OFF_ROUTES = Object.freeze({ coach: "plan/overview", "more/coach": "more/connections" });
  const coachOff = () => Boolean(AppState.state.data) && document.documentElement?.classList?.contains("coach-off") === true;
  const available = (route) => (coachOff() && COACH_OFF_ROUTES[route]) || route;
  const defaultRoute = () => available(AppNavigation.defaultRoute);
  let handlers = {};
  let configured = false;
  // How long a toast counts as belonging to the route change that follows it.
  const TOAST_FOLLOW_MS = 1500;
  let hashchangeRegistered = false;

  // Removed views whose content lives elsewhere now: the single sessions are in the calendar (#2258),
  // the former Leistung segment is split by sport and its links open Laufen (#2265), the week review
  // sits under the calendar week (#3298), and Darstellung became App (#3914). The check-in reminder links "plan/checkin" (#3953): the calendar opens, checkin-form.js opens the form.
  // The new-threshold notification links "more/profile/<sport>" (#4135): Profil opens, shared.js shows that sport's zones.
  const ROUTE_ALIASES = Object.freeze({ "analysis/sessions": "plan/overview", "analysis/performance": "analysis/running", "analysis/week": "plan/overview", "more/appearance": "more/app", "analysis/records": "analysis/running", "plan/checkin": "plan/overview", "more/profile/run": "more/profile", "more/profile/ride": "more/profile" });

  function routeFromHash(hash = globalThis.location.hash) {
    const rawRoute = String(hash || "").replace(/^#/, "").toLowerCase();
    const route = ROUTE_ALIASES[rawRoute] || rawRoute;
    return available(Object.hasOwn(routes, route) ? route : defaultRoute());
  }

  function hashContainsKnownRoute(hash = globalThis.location.hash) {
    // An old link is replaced by its new route, so it counts as unknown here.
    const rawRoute = String(hash || "").replace(/^#/, "").toLowerCase();
    return Object.hasOwn(routes, rawRoute) && available(rawRoute) === rawRoute;
  }

  function planSegmentFromRoute(route = AppState.state.route) {
    const segment = String(route || "").split("/")[1];
    return planSegments.includes(segment) ? segment : planSegments[0];
  }

  function baseRoute(route = AppState.state.route) {
    return String(route || defaultRoute()).split("/")[0];
  }

  function moreSegmentFromRoute(route = AppState.state.route) {
    const segment = String(route || "").split("/")[1];
    return moreSegments.includes(segment) ? segment : moreSegments[0];
  }

  function activatePanel(panelRoute, navigationRoute) {
    document.querySelectorAll(".nav-item, .panel").forEach((node) => node.classList.remove("active"));
    const navigation = document.querySelector(`.nav-item[data-route="${navigationRoute}"]`);
    const panel = document.querySelector(`#${routes[panelRoute]}`);
    if (!navigation || !panel) return null;
    document.querySelectorAll(".nav-item").forEach((item) => item.removeAttribute("aria-current"));
    document.querySelectorAll(`.nav-item[data-route="${navigationRoute}"]`).forEach((item) => {
      item.classList.add("active");
      item.setAttribute("aria-current", "page");
    });
    panel.classList.add("active");
    return panel;
  }

  function updateHistory(panelRoute, historyMode) {
    const targetHash = `#${panelRoute}`;
    if (globalThis.location.hash === targetHash) return;
    if (historyMode === "push") globalThis.history.pushState({ route: panelRoute }, "", targetHash);
    else if (historyMode === "replace") globalThis.history.replaceState({ route: panelRoute }, "", targetHash);
  }

  function rememberLeavingChat(state, currentPanel, mainRoute, historyMode) {
    if (currentPanel !== "chatPanel" || mainRoute === "coach") return;
    if (state.data && !state.chatInitialScrollPending && historyMode === "push") {
      state.chatScrollY = globalThis.scrollY;
    }
    if (state.chatRequest || state.chatServerOperationId) state.chatResponseScrollPending = true;
  }

  async function navigate(route, { historyMode = "none", focus = true } = {}) {
    if (!configured) throw new Error("AppRouter is not configured");
    const state = AppState.state;
    const panelRoute = available(routes[route] ? route : defaultRoute());
    const mainRoute = baseRoute(panelRoute);
    const shouldFocusPlannedToday = mainRoute === "plan" && planSegmentFromRoute(panelRoute) === "overview";
    const navigationRoute = linkRoutes[mainRoute] || mainRoute;
    // "Mehr" is one nav item for several panels, so the current route names the panel.
    const currentPanel = routes[state.route] || document.querySelector(".nav-item.active")?.dataset.panel || "chatPanel";
    if (currentPanel !== routes[panelRoute] && handlers.hasUnsavedChanges({ includeChatDraft: false })) {
      if (!(await handlers.confirmDiscardChanges())) return false;
      handlers.discardUnsavedChanges();
    }
    const returningToChat = currentPanel !== "chatPanel" && mainRoute === "coach";
    rememberLeavingChat(state, currentPanel, mainRoute, historyMode);
    const panel = activatePanel(panelRoute, navigationRoute);
    if (!panel) return false;
    state.plannedTodayFocusPending = shouldFocusPlannedToday;
    // A message belongs to the screen it was shown on; its undo does not follow to another one. One
    // shown a moment ago belongs to this very route change (a result that then opens its screen).
    if (panelRoute !== state.route && Date.now() - (globalThis.toast?.shownAt ?? 0) > TOAST_FOLLOW_MS) globalThis.hideToast?.();
    AppState.setRoute(panelRoute);
    handlers.renderActiveRoute(mainRoute, panelRoute);
    updateHistory(panelRoute, historyMode);
    if (state.data) handlers.renderStatus(state.data);
    handlers.restoreRouteScroll(mainRoute, returningToChat, shouldFocusPlannedToday);
    handlers.ensureRouteData(panelRoute);
    if (focus && !document.querySelector("#appShell")?.hidden) {
      panel.setAttribute("tabindex", "-1");
      panel.focus({ preventScroll: true });
    }
    return true;
  }

  async function syncFromHash() {
    const route = routeFromHash();
    const applied = await navigate(route, {
      historyMode: !hashContainsKnownRoute() ? "replace" : "none",
    });
    if (!applied && AppState.state.route) globalThis.history.replaceState({ route: AppState.state.route }, "", `#${AppState.state.route}`);
  }

  function configure(nextHandlers) {
    const requiredHandlers = [
      "hasUnsavedChanges",
      "confirmDiscardChanges",
      "discardUnsavedChanges",
      "renderActiveRoute",
      "renderStatus",
      "restoreRouteScroll",
      "ensureRouteData",
    ];
    if (!nextHandlers || requiredHandlers.some((name) => typeof nextHandlers[name] !== "function")) {
      throw new Error("AppRouter.configure requires all navigation handlers");
    }
    handlers = nextHandlers;
    configured = true;
    if (!hashchangeRegistered) {
      globalThis.addEventListener("hashchange", syncFromHash);
      hashchangeRegistered = true;
    }
  }

  return Object.freeze({
    configure,
    navigate,
    syncFromHash,
    routeFromHash,
    hashContainsKnownRoute,
    planSegmentFromRoute,
    baseRoute,
    moreSegmentFromRoute,
  });
})();
