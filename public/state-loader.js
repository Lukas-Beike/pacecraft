// A load renders once per arriving area; only its first render reloads the open nutrition view.
// The reload follows the state update because the diary keys "today" by the profile's zone.
function render(data, { reloadRoute = true } = {}) {
  state.data = data;
  if (reloadRoute && AppRouter.baseRoute() === "nutrition") { if (state.route === "nutrition/products") void reloadNutritionProducts({ background: true }); else void loadNutrition(); }
  renderAppVersion(data.app);
  renderStatus(data);
  renderPlanned(data.training_calendar || data.planned || []);
  renderLibrary(data.library || []);
  renderPlans();
  renderProfile(data.profile);
  renderCompetitions(data.competitions);
  renderGarmin(data.garmin);
  renderExternalCalendar(data);
  renderPerformance(data.performance);
  renderDiagnosticCapture(data.diagnostic_capture);
  renderSettings(data);
}

// Path key for an area-only refresh: it reads live provider-backed areas such as
// weather without recomputing the whole bootstrap a second time.
const LIVE_AREA_REFRESH = "live-areas";
// The last rendered state on this device, so every app start shows data at once
// while the fresh state loads. It survives app restarts and updates and is
// cleared by showLogin on logout, 401 and an unauthenticated start, and by a
// privacy deletion. A snapshot from other assets marks a pending update.
const STATE_SNAPSHOT_KEY = "coach-state-snapshot";
const VIEW_CACHE_KEY = "coach-view-cache";
// Earlier versions stored the latest Coach messages here; no message stays on the device.
try { localStorage.removeItem("coach-chat-cache"); } catch { }
const VIEW_CACHE_LIMIT = 24;
const STATE_SNAPSHOT_SAVE_DELAY_MS = 1000;
// Bump when the key shape of a stored area changes, so a snapshot of the older
// shape is not shown or reused for a failed area (2: neutral activity keys, #1413).
const STATE_SNAPSHOT_CONTRACT = 2;
const STATE_SNAPSHOT_ASSET = Array.from(document.scripts || [], (script) => script.src).join(" ") || document.currentScript?.src || "";
let stateSnapshotSaveTimer = null;
// Changes when the device data is cleared, so a view read that started before
// a logout or privacy deletion neither renders nor caches its response.
let viewCacheEpoch = 0;
// A load with failed areas still stores the loaded areas and keeps the previous
// snapshot's values for the failed ones, so a slow area does not hold back the
// next start. The bootstrap sends placeholders for these keys, so each failed
// area takes exactly its own keys from the previous snapshot. The profile
// comes with the bootstrap itself; training_calendar only with /api/plan, so the
// calendar renders the bootstrap's planned list until the plan area arrives.
let stateSnapshotFailedAreas = [];
const AREA_SNAPSHOT_KEYS = {
  plan: ["plans", "planned", "training_calendar", "planning_view", "planning_compliance", "weather", "parallel_cycling", "daily_planning_context", "planning"],
  weather: ["weather"],
  library: ["library", "library_next_cursor"],
  feedback: ["checkins", "local_feedback", "activity_feedback"],
};
// Set once loaded (not placeholder) data is rendered, so areas arriving during
// startup are stored before the whole start has finished; reset with the device data.
let stateSnapshotReady = false;
// Set while the shown data comes from the device snapshot, so areas that have not
// arrived keep showing it instead of the bootstrap's placeholders; reset with the device data.
let stateSnapshotShown = false;

function markStateSnapshotShown(shown) {
  stateSnapshotShown = shown;
}

function areaSnapshotKeys(area) {
  return area === "performance" ? ["performance", providerIds().garmin, "activities"] : AREA_SNAPSHOT_KEYS[area] || [];
}

// Also the snapshot of the previous app version: after an update a failed area
// keeps its stored data while that data still has the current shape.
function previousSnapshotData() {
  try {
    const snapshot = JSON.parse(localStorage.getItem(STATE_SNAPSHOT_KEY) || "null");
    return snapshot?.data && typeof snapshot.data === "object" && snapshotContractFits(snapshot) ? snapshot.data : {};
  } catch { return {}; }
}

function snapshotContractFits(snapshot) {
  return (snapshot.contract ?? 1) === STATE_SNAPSHOT_CONTRACT;
}

function snapshotValueShape(value) {
  if (Array.isArray(value)) return "array";
  return value === null ? "null" : typeof value;
}

function previousAreaFits(previous, keys) {
  return keys.some((key) => key in previous) && keys.every((key) => previous[key] == null || state.data?.[key] == null
    || snapshotValueShape(previous[key]) === snapshotValueShape(state.data[key]));
}

// The current state, with the stored keys of areas that are pending or failed.
// Without fitting stored data these keys are left out, so placeholders are never
// stored; only data shown from the snapshot itself is kept.
function stateSnapshotData() {
  const previous = stateSnapshotFailedAreas.length ? previousSnapshotData() : {};
  const data = { ...state.data };
  for (const area of stateSnapshotFailedAreas) {
    const keys = areaSnapshotKeys(area).filter(Boolean);
    const fits = previousAreaFits(previous, keys);
    for (const key of keys) {
      if (fits && key in previous) data[key] = previous[key];
      else if (!stateSnapshotShown) delete data[key];
    }
  }
  return data;
}

function saveStateSnapshot() {
  clearTimeout(stateSnapshotSaveTimer);
  stateSnapshotSaveTimer = null;
  if (!(state.initialStateLoaded || stateSnapshotReady) || !state.data || state.replaceDataOnLoad) return;
  writeStateSnapshot(JSON.stringify({ asset: STATE_SNAPSHOT_ASSET, contract: STATE_SNAPSHOT_CONTRACT, saved_at: state.dataStandAt ?? null, data: stateSnapshotData() }));
}

function writeStateSnapshot(snapshot) {
  try {
    localStorage.setItem(STATE_SNAPSHOT_KEY, snapshot);
  } catch {
    // The view cache gives way to the state snapshot when storage is full.
    try {
      localStorage.removeItem(VIEW_CACHE_KEY);
      localStorage.setItem(STATE_SNAPSHOT_KEY, snapshot);
    } catch { try { localStorage.removeItem(STATE_SNAPSHOT_KEY); } catch { } }
  }
}

// Coalesces the saves after loaded state, so an app closed by the system still
// starts with recent data.
function scheduleStateSnapshotSave() {
  if (stateSnapshotSaveTimer === null) stateSnapshotSaveTimer = setTimeout(saveStateSnapshot, STATE_SNAPSHOT_SAVE_DELAY_MS);
}

function readStateSnapshot() {
  try {
    const snapshot = JSON.parse(localStorage.getItem(STATE_SNAPSHOT_KEY) || "null");
    if (!snapshot?.data || typeof snapshot.data !== "object" || !snapshotContractFits(snapshot)) return null;
    return { data: snapshot.data, updated: snapshot.asset !== STATE_SNAPSHOT_ASSET, savedAt: Number(snapshot.saved_at) || null };
  } catch { return null; }
}

function clearStateSnapshot() {
  viewCacheEpoch += 1;
  stateSnapshotReady = false;
  stateSnapshotShown = false;
  state.dataStandAt = null;
  clearTimeout(stateSnapshotSaveTimer);
  stateSnapshotSaveTimer = null;
  try {
    localStorage.removeItem(STATE_SNAPSHOT_KEY);
    localStorage.removeItem(VIEW_CACHE_KEY);
  } catch { }
}

function readViewCacheEntries() {
  try {
    const cache = JSON.parse(localStorage.getItem(VIEW_CACHE_KEY) || "null");
    return cache?.asset === STATE_SNAPSHOT_ASSET && Array.isArray(cache.entries) ? cache.entries : [];
  } catch { return []; }
}

// The last response of a view read, shown while the view loads it again.
function readViewCache(path) {
  return readViewCacheEntries().find(([key]) => key === path)?.[1] ?? null;
}

function rememberViewCache(path, value, epoch) {
  if (!state.data || epoch !== viewCacheEpoch) return;
  const entries = [[path, value], ...readViewCacheEntries().filter(([key]) => key !== path)].slice(0, VIEW_CACHE_LIMIT);
  try {
    localStorage.setItem(VIEW_CACHE_KEY, JSON.stringify({ asset: STATE_SNAPSHOT_ASSET, entries }));
  } catch {
    try { localStorage.removeItem(VIEW_CACHE_KEY); } catch { }
  }
}

function loadStateRequests(areas, query) {
  const requests = [];
  if (areas.has("plan")) requests.push(["plan", api(`/api/plan${query}`)]);
  // The Offen list is read beside the plan, outside the areas: a failed read never fails the load (#4585).
  if (areas.has("plan")) void globalThis.refreshOffen?.();
  if (areas.has("weather") && !areas.has("plan")) requests.push(["weather", api(`/api/weather${query}`)]);
  if (areas.has("library")) requests.push(["library", api("/api/library?limit=100")]);
  if (areas.has("performance")) requests.push(["performance", api("/api/performance")]);
  if (areas.has("feedback")) requests.push(["feedback", api("/api/feedback")]);
  if (areas.has("profile")) requests.push(["profile", api("/api/profile")]);
  // One settled promise per area, so each area is applied as soon as it arrives.
  return requests.map(async ([area, request]) => {
    try { return [area, await request, null]; }
    catch (error) { return [area, null, error]; }
  });
}

function applyLoadedArea(payload, area, result, error, bootstrap) {
  if (error) return { applied: false, error: `${area}: ${error.message}` };
  if (area === "plan") Object.assign(payload, result);
  if (area === "weather") Object.assign(payload, { weather: result });
  if (area === "library") Object.assign(payload, { library: result.workouts || [], library_next_cursor: result.next_cursor });
  if (area === "performance") Object.assign(payload, result);
  if (area === "feedback") Object.assign(payload, result);
  if (area === "profile") Object.assign(payload, { profile: result.profile || bootstrap.profile, competitions: result.competitions || bootstrap.competitions, first_threshold_estimate: result.first_threshold_estimate ?? null, lt2_estimates: result.lt2_estimates ?? null, threshold_offers: result.threshold_offers ?? [] });
  state.loadedAreas.add(area);
  return { applied: true, area };
}

function mergeLoadedResults(payload, results, bootstrap) {
  const failures = [];
  const appliedAreas = [];
  results.forEach(([area, result, error]) => {
    const outcome = applyLoadedArea(payload, area, result, error, bootstrap);
    if (outcome.error) failures.push(outcome.error);
    if (outcome.applied) appliedAreas.push(outcome.area);
  });
  return { failures, appliedAreas };
}

function applyLoadedStateVersions(payload, appliedAreas, bootstrap, liveVersions) {
  payload.state_versions = { ...state.data?.state_versions };
  for (const area of appliedAreas) {
    const versionKeys = { feedback: ["checkins", "activity_feedback"], performance: ["performance", providerIds().garmin, "activities"].filter(Boolean) }[area] || [area];
    for (const key of versionKeys) {
      // A live load has no bootstrap; it read at least the versions requested before it started.
      const version = bootstrap.state_versions?.[key] ?? liveVersions?.[key];
      if (version !== undefined) payload.state_versions[key] = version;
    }
  }
}

// Areas the bootstrap does not cover keep their loaded values, unless the current
// data is only a placeholder (a startup snapshot or data from before a privacy
// deletion) that the next bootstrap must replace.
function bootstrapPayload(bootstrap, liveAreasOnly) {
  const existing = state.replaceDataOnLoad && !liveAreasOnly ? {} : state.data || {};
  const payload = { ...existing, ...bootstrap };
  ["library", "library_next_cursor", "plans", "planned", "training_calendar", "planning_view", "planning_compliance", "weather", "parallel_cycling", "daily_planning_context", "planning", "performance", providerIds().garmin, "checkins", "local_feedback", "activity_feedback"].filter(Boolean).forEach((key) => {
    if (existing[key] !== undefined) payload[key] = existing[key];
  });
  if (Array.isArray(bootstrap.competitions)) payload.competitions = withLoadedRaceResults(bootstrap.competitions, existing.competitions);
  return payload;
}

// The bootstrap carries raw competitions; keep the race results the last profile
// read added to the same event on the same date until the next profile read.
function withLoadedRaceResults(competitions, loaded) {
  if (!Array.isArray(loaded)) return competitions;
  const results = new Map(loaded.filter((item) => item?.result).map((item) => [String(item.id), item]));
  return competitions.map((item) => {
    const previous = results.get(String(item?.id));
    return previous && !item.result && previous.event_date === item.event_date ? { ...item, result: previous.result } : item;
  });
}

function renderLoadedState(payload, liveAreasOnly, options) {
  // The Offen answer (#4585) is read on its own and written to the shown data when it arrives, so a payload
  // built before that must not take it back; the card then stays and only updates in place. Data left from
  // before a privacy deletion is not carried; the shown device snapshot is.
  if (state.data?.briefing !== undefined && (!state.replaceDataOnLoad || stateSnapshotShown)) payload.briefing = state.data.briefing;
  if (!liveAreasOnly) state.replaceDataOnLoad = false;
  render(payload, options);
}

// While the device snapshot is shown, pending areas keep its values on screen.
function withShownSnapshotAreas(payload, pendingAreas) {
  if (!stateSnapshotShown) return payload;
  const shown = state.data || {};
  const view = { ...payload };
  for (const area of pendingAreas) {
    for (const key of areaSnapshotKeys(area)) if (key && shown[key] !== undefined) view[key] = shown[key];
  }
  return view;
}

// Renders the merged areas and stores them; failed areas keep their stored values.
function renderCompletedState(payload, liveAreasOnly, failedAreas, options) {
  // The shown data is as old as its oldest area: a failed area keeps the earlier time.
  if (!failedAreas.length && !liveAreasOnly) state.dataStandAt = Date.now();
  renderLoadedState(withShownSnapshotAreas(payload, failedAreas), liveAreasOnly, options);
  if (!liveAreasOnly) {
    stateSnapshotFailedAreas = failedAreas;
    stateSnapshotReady = true;
    if (!failedAreas.length) stateSnapshotShown = false;
  }
  scheduleStateSnapshotSave();
}

// A failed sign-in is handled by the login flow, not the status card.
function showStateLoadFailure(error, requestedAreas = [], bootstrapRead = true) {
  if (error?.status === 401 || /Authentication/.test(error.message)) return;
  updateStatusSources({ loading: null, load_failure: { level: "critical", title: "Trainingsdaten konnten nicht geladen werden", detail: error.message, stand: true } });
  if (!bootstrapRead && (!requestedAreas || requestedAreas.includes("profile"))) renderCompetitionReadStatus("error");
}

function stateLoadRequest(path, requestedAreas) {
  const liveAreasOnly = path === LIVE_AREA_REFRESH;
  const areas = new Set(requestedAreas || ["plan", "library", "performance", "feedback", "profile"]);
  return {
    liveAreasOnly,
    // A version requested after this point is read by the follow-up load, not this one.
    liveVersions: liveAreasOnly ? { ...state.requestedStateVersions } : null,
    query: path.includes("local=1") ? "?local=1" : "",
    areas,
  };
}

// Each area is rendered and stored as soon as it arrives, not when the slowest one does.
async function renderAreasAsTheyArrive(domainData, areas, load) {
  const { current, payload, bootstrap, liveVersions, liveAreasOnly } = load;
  const failures = [];
  // Areas without loaded data yet, still pending or failed, keep their stored values;
  // a failed area stays so until a later load brings its data.
  const unsettled = new Set(liveAreasOnly ? areas : [...areas, ...stateSnapshotFailedAreas]);
  if (areas.has("plan")) unsettled.delete("weather");
  let rendered = false;
  await Promise.all(domainData.map(async (request) => {
    const result = await request;
    if (current() && result[0] === "profile") renderCompetitionReadStatus(result[2] ? "error" : "ready");
    if (!current()) return;
    const outcome = mergeLoadedResults(payload, [result], bootstrap);
    failures.push(...outcome.failures);
    if (!outcome.appliedAreas.length) return;
    outcome.appliedAreas.forEach((area) => unsettled.delete(area));
    applyLoadedStateVersions(payload, outcome.appliedAreas, bootstrap, liveVersions);
    renderCompletedState(payload, liveAreasOnly, [...unsettled], { reloadRoute: !rendered });
    rendered = true;
  }));
  return { failures, unsettled, rendered };
}

async function loadState(path = "/api/bootstrap", requestedAreas = null) {
  let bootstrapRead = false;
  const requestSequence = ++state.loadSequence;
  const sessionGeneration = state.sessionGeneration;
  const initialLoad = $("#appShell").classList.contains("is-loading");
  try {
    const { liveAreasOnly, liveVersions, query, areas } = stateLoadRequest(path, requestedAreas);
    // The area reads do not depend on the bootstrap, so they run alongside it.
    if (areas.has("profile")) renderCompetitionReadStatus("loading");
    const domainData = loadStateRequests(areas, query);
    // Startup syncs and the one-time canonical backfill can keep the server busy for longer than the default timeout.
    const bootstrap = liveAreasOnly ? {} : await api(path, { timeoutMs: 90_000 });
    if (sessionGeneration !== state.sessionGeneration) return;
    bootstrapRead = true;
    const payload = bootstrapPayload(bootstrap, liveAreasOnly);
    if (initialLoad && requestSequence === state.loadSequence) {
      renderLoadedState(payload, liveAreasOnly);
      // A stored snapshot may already have revealed the shell.
      if ($("#appShell").classList.contains("is-loading")) finishAppShellLoading();
      // Anbindungen may already be shown after a start or re-login, before any route change read it.
      refreshOpenProviderChecks();
    }
    const current = () => sessionGeneration === state.sessionGeneration && requestSequence === state.loadSequence;
    const { failures, unsettled, rendered } = await renderAreasAsTheyArrive(domainData, areas, {
      current, payload, bootstrap, liveVersions, liveAreasOnly,
    });
    if (!current()) return;
    if (!rendered) renderCompletedState(payload, liveAreasOnly, [...unsettled]);
    else if (!liveAreasOnly) {
      stateSnapshotFailedAreas = [...unsettled];
      scheduleStateSnapshotSave();
    }
    if (failures.length) throw new Error(failures.join("; "));
  } catch (error) {
    if (sessionGeneration === state.sessionGeneration) showStateLoadFailure(error, requestedAreas, bootstrapRead);
  } finally {
    if (sessionGeneration === state.sessionGeneration) finishStateLoad();
  }
}

function finishStateLoad() {
  if ($("#appShell").classList.contains("is-loading")) finishAppShellLoading();
}

function areaLoading(area) {
  return state.loadingAreas.has(area) || [...state.pendingLoads.values()].some((areas) => areas.has(area));
}

function load(path = "/api/bootstrap", requestedAreas = null) {
  const areas = state.pendingLoads.get(path) || new Set();
  (requestedAreas || currentPlanLoadAreas()).forEach((area) => areas.add(area));
  state.pendingLoads.set(path, areas);
  if (state.loadPromise) return state.loadPromise;
  const generation = state.sessionGeneration;
  const promise = (async () => {
    while (state.pendingLoads.size && generation === state.sessionGeneration) {
      const [nextPath, nextAreas] = state.pendingLoads.entries().next().value;
      state.pendingLoads.delete(nextPath);
      state.loadingAreas = nextAreas;
      try { await loadState(nextPath, [...nextAreas]); }
      finally { state.loadingAreas = new Set(); }
    }
  })();
  const tracked = promise.finally(() => {
    if (state.loadPromise !== tracked) return;
    state.loadPromise = null;
    // Versions are only "already requested" while their load chain is open.
    if (!state.pendingLoads.size) state.requestedStateVersions = {};
    reloadForUpdateWhenSafe();
  });
  state.loadPromise = tracked;
  return tracked;
}

async function loadInitialState() {
  const sessionGeneration = state.sessionGeneration;
  state.initialStateLoaded = false;
  const route = AppRouter.routeFromHash();
  AppState.setPlanSegment(AppRouter.planSegmentFromRoute(route));
  // The calendar and library load with the start, so opening them shows data at once.
  await load("/api/bootstrap?local=1", ["performance", "feedback", "profile", "plan", "library"]);
  if (sessionGeneration !== state.sessionGeneration) return;
  // An update start whose fresh data failed shows the stored data and retries.
  if (!state.data && showStateSnapshot(readStateSnapshot())) { retryBootstrapAuth(); return; }
  state.initialStateLoaded = true;
  scheduleStateSnapshotSave();
  void syncPushSubscription();
  // Refresh stale weather in the background; the local bootstrap is already current.
  if (state.data?.profile?.weather_location) {
    void load(LIVE_AREA_REFRESH, AppRouter.baseRoute() === "plan" ? ["plan"] : ["weather"]);
  }
  connectStateEvents();
}
