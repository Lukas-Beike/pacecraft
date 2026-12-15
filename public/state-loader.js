// A load renders once per arriving area; only its first render reloads the open nutrition view.
// The reload follows the state update because the diary keys "today" by the profile's zone.
function render(data, { reloadRoute = true } = {}) {
  state.data = data;
  if (data.profile) rememberTimezone(data.profile.timezone);
  if (reloadRoute && AppRouter.baseRoute() === "nutrition") { if (state.route === "nutrition/products") void reloadNutritionProducts({ background: true }); else void loadNutrition(); }
  renderAppVersion(data.app);
  renderStatus(data);
  renderProfile(data.profile || {});
  renderGarmin(data.garmin || {});
  renderBodyAnalysis(data.body_history);
  renderDiagnosticCapture(data.diagnostic_capture);
  renderSettings(data);
}

// The last rendered state on this device, so every app start shows data at once
// while the fresh state loads. It survives app restarts and updates and is
// cleared by showLogin on logout, 401 and an unauthenticated start, and by a
// privacy deletion. A snapshot from other assets marks a pending update.
const STATE_SNAPSHOT_KEY = "coach-state-snapshot";
const VIEW_CACHE_KEY = "coach-view-cache";
// The athlete's time zone (a name, no secret) of the last render, so "today" is the athlete's day
// before this start has its profile. Cleared with the other device data.
const TIMEZONE_KEY = "coach-athlete-timezone";

function rememberedTimezone() {
  try { return localStorage.getItem(TIMEZONE_KEY) || ""; } catch { return ""; }
}

function rememberTimezone(timeZone) {
  try {
    if (!timeZone) localStorage.removeItem(TIMEZONE_KEY);
    else if (timeZone !== rememberedTimezone()) localStorage.setItem(TIMEZONE_KEY, timeZone);
  } catch { }
}
// Earlier versions stored the latest Coach messages here; no message stays on the device.
try { localStorage.removeItem("coach-chat-cache"); } catch { }
const VIEW_CACHE_LIMIT = 24;
const STATE_SNAPSHOT_SAVE_DELAY_MS = 1000;
// Bump when the key shape of a stored area changes, so a snapshot of the older
// shape is not shown or reused for a failed area (3: no training areas, body history).
const STATE_SNAPSHOT_CONTRACT = 3;
const STATE_SNAPSHOT_ASSET = Array.from(document.scripts || [], (script) => script.src).join(" ") || document.currentScript?.src || "";
let stateSnapshotSaveTimer = null;
// Changes when the device data is cleared, so a view read that started before
// a logout or privacy deletion neither renders nor caches its response.
let viewCacheEpoch = 0;
// A load with failed areas still stores the loaded areas and keeps the previous
// snapshot's values for the failed ones, so a slow area does not hold back the
// next start. Each failed area takes exactly its own keys from the previous snapshot.
// The profile comes with the bootstrap itself; the body history only with /api/body/history.
let stateSnapshotFailedAreas = [];
const AREA_SNAPSHOT_KEYS = {
  body: ["body_history"],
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
  return AREA_SNAPSHOT_KEYS[area] || [];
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
    localStorage.removeItem(TIMEZONE_KEY);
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

function loadStateRequests(areas) {
  const requests = [];
  if (areas.has("body")) requests.push(["body", api("/api/body/history")]);
  if (areas.has("profile")) requests.push(["profile", api("/api/profile")]);
  // One settled promise per area, so each area is applied as soon as it arrives.
  return requests.map(async ([area, request]) => {
    try { return [area, await request, null]; }
    catch (error) { return [area, null, error]; }
  });
}

function applyLoadedArea(payload, area, result, error, bootstrap) {
  if (error) return { applied: false, error: `${area}: ${error.message}` };
  if (area === "body") Object.assign(payload, { body_history: result });
  if (area === "profile") Object.assign(payload, { profile: result.profile || bootstrap.profile });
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

function applyLoadedStateVersions(payload, appliedAreas, bootstrap) {
  payload.state_versions = { ...state.data?.state_versions };
  for (const area of appliedAreas) {
    const version = bootstrap.state_versions?.[area];
    if (version !== undefined) payload.state_versions[area] = version;
  }
}

// Areas the bootstrap does not cover keep their loaded values, unless the current
// data is only a placeholder (a startup snapshot or data from before a privacy
// deletion) that the next bootstrap must replace.
function bootstrapPayload(bootstrap) {
  const existing = state.replaceDataOnLoad ? {} : state.data || {};
  const payload = { ...existing, ...bootstrap };
  if (existing.body_history !== undefined) payload.body_history = existing.body_history;
  return payload;
}

function renderLoadedState(payload, options) {
  state.replaceDataOnLoad = false;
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
function renderCompletedState(payload, failedAreas, options) {
  // The shown data is as old as its oldest area: a failed area keeps the earlier time.
  if (!failedAreas.length) state.dataStandAt = Date.now();
  renderLoadedState(withShownSnapshotAreas(payload, failedAreas), options);
  stateSnapshotFailedAreas = failedAreas;
  stateSnapshotReady = true;
  if (!failedAreas.length) stateSnapshotShown = false;
  scheduleStateSnapshotSave();
}

// A failed sign-in is handled by the login flow, not the status card.
function showStateLoadFailure(error) {
  if (error?.status === 401 || /Authentication/.test(error.message)) return;
  updateStatusSources({ loading: null, load_failure: { level: "critical", title: "Daten konnten nicht geladen werden", detail: error.message, stand: true } });
}

// Each area is rendered and stored as soon as it arrives, not when the slowest one does.
async function renderAreasAsTheyArrive(domainData, areas, load) {
  const { current, payload, bootstrap } = load;
  const failures = [];
  // Areas without loaded data yet, still pending or failed, keep their stored values;
  // a failed area stays so until a later load brings its data.
  const unsettled = new Set([...areas, ...stateSnapshotFailedAreas]);
  let rendered = false;
  await Promise.all(domainData.map(async (request) => {
    const result = await request;
    if (!current()) return;
    const outcome = mergeLoadedResults(payload, [result], bootstrap);
    failures.push(...outcome.failures);
    if (!outcome.appliedAreas.length) return;
    outcome.appliedAreas.forEach((area) => unsettled.delete(area));
    applyLoadedStateVersions(payload, outcome.appliedAreas, bootstrap);
    renderCompletedState(payload, [...unsettled], { reloadRoute: !rendered });
    rendered = true;
  }));
  return { failures, unsettled, rendered };
}

async function loadState(path = "/api/bootstrap", requestedAreas = null) {
  const requestSequence = ++state.loadSequence;
  const sessionGeneration = state.sessionGeneration;
  const initialLoad = $("#appShell").classList.contains("is-loading");
  try {
    const areas = new Set(requestedAreas || ["body", "profile"]);
    // The area reads do not depend on the bootstrap, so they run alongside it.
    const domainData = loadStateRequests(areas);
    // Startup syncs can keep the server busy for longer than the default timeout.
    const bootstrap = await api(path, { timeoutMs: 90_000 });
    if (sessionGeneration !== state.sessionGeneration) return;
    const payload = bootstrapPayload(bootstrap);
    if (initialLoad && requestSequence === state.loadSequence) {
      renderLoadedState(payload);
      // A stored snapshot may already have revealed the shell.
      if ($("#appShell").classList.contains("is-loading")) finishAppShellLoading();
      // Anbindungen may already be shown after a start or re-login, before any route change read it.
      refreshOpenProviderChecks();
    }
    const current = () => sessionGeneration === state.sessionGeneration && requestSequence === state.loadSequence;
    const { failures, unsettled, rendered } = await renderAreasAsTheyArrive(domainData, areas, { current, payload, bootstrap });
    if (!current()) return;
    if (!rendered) renderCompletedState(payload, [...unsettled]);
    else {
      stateSnapshotFailedAreas = [...unsettled];
      scheduleStateSnapshotSave();
    }
    if (failures.length) throw new Error(failures.join("; "));
  } catch (error) {
    if (sessionGeneration === state.sessionGeneration) showStateLoadFailure(error);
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
  (requestedAreas || ["profile", "body"]).forEach((area) => areas.add(area));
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
  // The profile and the body history load with the start, so opening them shows data at once.
  await load("/api/bootstrap?local=1", ["profile", "body"]);
  if (sessionGeneration !== state.sessionGeneration) return;
  // An update start whose fresh data failed shows the stored data and retries.
  if (!state.data && showStateSnapshot(readStateSnapshot())) { retryBootstrapAuth(); runCaptureShortcut(); return; }
  state.initialStateLoaded = true;
  runCaptureShortcut();
  scheduleStateSnapshotSave();
  void syncPushSubscription();
  connectStateEvents();
}
