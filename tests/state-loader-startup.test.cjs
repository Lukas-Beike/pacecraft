const assert = require("node:assert/strict");
const vm = require("node:vm");
const { test } = require("node:test");
const { loadPublicScript, extractFunctions } = require("./frontend-harness.cjs");


function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

// Loads public/state-loader.js with recorded API calls and stubbed rendering.
function loader({ asset = "/state-loader.js?v=1", storage = new Map() } = {}) {
  const calls = [];
  const apiOptions = new Map();
  const responses = new Map();
  const renders = [];
  const updateChecks = [];
  const shell = { loading: false, hidden: false };
  shell.classList = { contains: () => shell.loading, add() {}, remove() {} };
  const state = {
    data: null,
    sessionGeneration: 0,
    loadSequence: 0,
    loadPromise: null,
    pendingLoads: new Map(),
    loadingAreas: new Set(),
    loadedAreas: new Set(),
    initialStateLoaded: false,
    replaceDataOnLoad: false,
  };
  const context = loadPublicScript("state-loader.js", {
    state,
    document: { currentScript: { src: asset } },
    setTimeout,
    clearTimeout,
    btoa,
    localStorage: {
      getItem: (key) => (storage.has(key) ? storage.get(key) : null),
      setItem: (key, value) => storage.set(key, String(value)),
      removeItem: (key) => storage.delete(key),
    },
    $: () => shell,
    providerIds: () => ({ garmin: "garmin" }),
    updateStatusSources() {},
    refreshOpenProviderChecks() {},
    finishAppShellLoading() {},
    reloadForUpdateWhenSafe() { updateChecks.push(state.loadPromise); },
    api(requestPath, options) {
      calls.push(requestPath);
      if (options) apiOptions.set(requestPath, options);
      const response = responses.get(requestPath) || deferred();
      responses.set(requestPath, response);
      return response.promise;
    },
  });
  context.render = (data) => { state.data = data; renders.push(data); };
  const respond = (requestPath, body) => {
    const response = responses.get(requestPath) || deferred();
    responses.set(requestPath, response);
    response.resolve(body);
  };
  const refuse = (requestPath, error) => {
    const response = responses.get(requestPath) || deferred();
    responses.set(requestPath, response);
    response.reject(error);
  };
  return { context, state, shell, calls, apiOptions, renders, respond, refuse, storage, updateChecks };
}

const BODY = "/api/body/history";

test("area reads start before the bootstrap response arrives", async () => {
  const { context, calls, respond } = loader();
  const loading = context.load("/api/bootstrap?local=1", ["body", "profile"]);
  await Promise.resolve();
  assert.deepEqual(plain(calls), [BODY, "/api/profile", "/api/bootstrap?local=1"]);
  respond(BODY, { windows: {} });
  respond("/api/profile", { profile: { name: "Ada" } });
  respond("/api/bootstrap?local=1", { state_versions: { body: 2 } });
  await loading;
});

test("a load without arguments reads the bootstrap and the start areas", async () => {
  const { context, state, calls, respond } = loader();
  const loading = context.load();
  await Promise.resolve();
  assert.deepEqual(plain(calls), [BODY, "/api/profile", "/api/bootstrap"]);
  respond(BODY, {});
  respond("/api/profile", {});
  respond("/api/bootstrap", { state_versions: {} });
  await loading;
  assert.equal(typeof state.dataStandAt, "number");
  assert.deepEqual(plain(vm.runInContext("stateSnapshotFailedAreas", context)), []);
});

test("the bootstrap read may take 90 seconds, an area read uses the standard timeout", async () => {
  const { context, calls, apiOptions, respond } = loader();
  const loading = context.load("/api/bootstrap?local=1", ["body"]);
  await Promise.resolve();
  respond(BODY, { windows: {} });
  respond("/api/bootstrap?local=1", { state_versions: {} });
  await loading;
  assert.equal(apiOptions.get("/api/bootstrap?local=1").timeoutMs, 90_000);
  assert.equal(apiOptions.get(BODY)?.timeoutMs, undefined);
  assert.equal(calls.length, 2);
});

test("an area is reported loading only while a request for it is in flight", async () => {
  const { context, respond } = loader();
  const loading = context.load("/api/bootstrap?local=1", ["body"]);
  assert.equal(context.areaLoading("body"), true);
  assert.equal(context.areaLoading("profile"), false);
  respond(BODY, {});
  respond("/api/bootstrap?local=1", {});
  await loading;
  assert.equal(context.areaLoading("body"), false);
});

test("the state snapshot is saved only after a full load and marks an update across assets", () => {
  const first = loader();
  first.state.data = { messages: [{ id: 1 }] };
  first.context.saveStateSnapshot();
  assert.equal(first.storage.size, 0);
  first.state.initialStateLoaded = true;
  first.state.dataStandAt = 1_700_000_000_000;
  first.context.saveStateSnapshot();
  // The snapshot keeps when its data was loaded, for "Stand vor X min".
  const { savedAt, ...same } = plain(loader({ storage: first.storage }).context.readStateSnapshot());
  assert.deepEqual(same, { data: { messages: [{ id: 1 }] }, updated: false });
  assert.equal(savedAt, 1_700_000_000_000);
  const { savedAt: laterSavedAt, ...updated } = plain(loader({ storage: first.storage, asset: "/state-loader.js?v=2" }).context.readStateSnapshot());
  assert.deepEqual(updated, { data: { messages: [{ id: 1 }] }, updated: true });
  assert.equal(laterSavedAt, savedAt);
  first.context.clearStateSnapshot();
  assert.equal(first.context.readStateSnapshot(), null);
});

test("a completed load schedules one coalesced snapshot save", async () => {
  const { context, state, storage, respond } = loader();
  state.initialStateLoaded = true;
  const loading = context.load("/api/bootstrap", ["body"]);
  respond("/api/bootstrap", { state_versions: {} });
  respond(BODY, { windows: { "91d": { days: 91 } } });
  await loading;
  assert.equal(storage.size, 0);
  await new Promise((done) => setTimeout(done, vm.runInContext("STATE_SNAPSHOT_SAVE_DELAY_MS", context) + 50));
  assert.deepEqual(plain(context.readStateSnapshot().data.body_history), { windows: { "91d": { days: 91 } } });
});

test("a snapshot of an older key shape is neither shown nor reused for a failed area", () => {
  const storage = new Map([["coach-state-snapshot", JSON.stringify({ asset: "earlier-assets", data: { training_calendar: [{ moving_time: 3600 }] } })]]);
  const current = loader({ storage });
  assert.equal(current.context.readStateSnapshot(), null);
  assert.deepEqual(plain(current.context.previousSnapshotData()), {});
  current.state.data = { training_calendar: [] };
  current.state.initialStateLoaded = true;
  current.context.saveStateSnapshot();
  assert.equal(JSON.parse(storage.get("coach-state-snapshot")).contract, vm.runInContext("STATE_SNAPSHOT_CONTRACT", current.context));
  const { savedAt, ...snapshot } = plain(loader({ storage }).context.readStateSnapshot());
  assert.deepEqual(snapshot, { data: { training_calendar: [] }, updated: false });
  // Data of unknown age is saved without a time, so no wrong age is shown later.
  assert.equal(savedAt, null);
});

test("the view cache keeps recent reads for the same assets and is cleared with the snapshot", () => {
  const first = loader();
  first.context.rememberViewCache("/api/nutrition/week", { days: [1] }, 0);
  assert.equal(first.storage.size, 0);
  first.state.data = {};
  first.context.rememberViewCache("/api/nutrition/week", { days: [1] }, 0);
  first.context.rememberViewCache("/api/nutrition/week", { days: [2] }, 0);
  assert.deepEqual(plain(first.context.readViewCache("/api/nutrition/week")), { days: [2] });
  assert.equal(first.context.readViewCache("/api/analysis/season"), null);
  assert.equal(loader({ storage: first.storage, asset: "/state-loader.js?v=2" }).context.readViewCache("/api/nutrition/week"), null);
  const limit = vm.runInContext("VIEW_CACHE_LIMIT", first.context);
  for (let index = 0; index <= limit; index += 1) first.context.rememberViewCache(`/view/${index}`, index, 0);
  assert.equal(first.context.readViewCache("/view/0"), null);
  assert.equal(first.context.readViewCache(`/view/${limit}`), limit);
  first.context.clearStateSnapshot();
  assert.equal(first.storage.size, 0);
  // A read that started before the clear does not store its response.
  first.context.rememberViewCache("/api/nutrition/week", { days: [3] }, 0);
  assert.equal(first.context.readViewCache("/api/nutrition/week"), null);
  first.context.rememberViewCache("/api/nutrition/week", { days: [3] }, vm.runInContext("viewCacheEpoch", first.context));
  assert.deepEqual(plain(first.context.readViewCache("/api/nutrition/week")), { days: [3] });
});

test("snapshot data never overrides the startup bootstrap or claims its versions", async () => {
  const { context, state, shell, respond } = loader();
  shell.loading = true;
  const loading = context.load("/api/bootstrap?local=1", ["body"]);
  context.render({ profile: { name: "stale" }, body_history: { stale: true }, state_versions: { profile: 1 } });
  state.replaceDataOnLoad = true;
  respond("/api/bootstrap?local=1", { profile: { name: "fresh" }, state_versions: { profile: 2, body: 5 } });
  respond(BODY, { windows: { fresh: true } });
  await loading;
  assert.deepEqual(plain(state.data.profile), { name: "fresh" });
  assert.deepEqual(plain(state.data.body_history), { windows: { fresh: true } });
  assert.deepEqual(plain(state.data.state_versions), { profile: 2, body: 5 });
  assert.equal(state.replaceDataOnLoad, false);
});

test("placeholder data is never saved and only a bootstrap load replaces it", async () => {
  const { context, state, storage, respond } = loader();
  state.initialStateLoaded = true;
  state.data = { profile: { name: "deleted" }, body_history: { stale: true } };
  state.replaceDataOnLoad = true;
  context.saveStateSnapshot();
  assert.equal(storage.size, 0);
  const full = context.load("/api/bootstrap", ["body"]);
  respond("/api/bootstrap", { profile: {}, state_versions: {} });
  respond(BODY, { windows: {} });
  await full;
  assert.deepEqual(plain(state.data.profile), {});
  assert.equal(state.replaceDataOnLoad, false);
  context.saveStateSnapshot();
  assert.equal(storage.size, 1);
});

test("a load that started before a privacy deletion is dropped", async () => {
  const { context, state, respond } = loader();
  state.data = { profile: { name: "deleted" } };
  const loading = context.load("/api/bootstrap", ["body"]);
  state.loadSequence += 1;
  state.replaceDataOnLoad = true;
  respond("/api/bootstrap", { state_versions: {} });
  respond(BODY, { windows: { deleted: true } });
  await loading;
  assert.equal(state.replaceDataOnLoad, true);
  assert.equal(state.loadedAreas.has("body"), false);
  assert.deepEqual(plain(state.data.profile), { name: "deleted" });
});

test("a full storage drops the view cache before the state snapshot", () => {
  // Storage that has room for the snapshot only once the view cache is gone.
  class FullStorage extends Map {
    set(key, value) {
      if (key === "coach-state-snapshot" && this.has("coach-view-cache")) throw new Error("QuotaExceededError");
      return super.set(key, value);
    }
  }
  const { context, state, storage } = loader({ storage: new FullStorage() });
  state.data = { messages: [{ id: 1 }] };
  context.rememberViewCache("/api/nutrition/week", { days: [1] }, 0);
  state.initialStateLoaded = true;
  context.saveStateSnapshot();
  assert.equal(storage.has("coach-view-cache"), false);
  assert.deepEqual(plain(context.readStateSnapshot().data), { messages: [{ id: 1 }] });
});


test("a load with a failed area stores the loaded areas and keeps the previous failed one", async () => {
  const { context, state, respond } = loader();
  state.initialStateLoaded = true;
  state.data = { body_history: { windows: { old: true } }, profile: { name: "Ada" } };
  context.saveStateSnapshot();
  // A start from the snapshot replaces all data; the failed body history has no placeholder.
  state.replaceDataOnLoad = true;
  const placeholders = { state_versions: {}, profile: { name: "Ada" } };
  const failing = context.load("/api/bootstrap", ["body", "profile"]);
  respond("/api/bootstrap", placeholders);
  respond("/api/profile", { profile: { name: "Bea" } });
  respond(BODY, Promise.reject(new Error("offline")));
  await failing;
  assert.equal(state.data.body_history, undefined);
  context.saveStateSnapshot();
  const stored = context.readStateSnapshot().data;
  assert.deepEqual(plain([stored.profile, stored.body_history]), [{ name: "Bea" }, { windows: { old: true } }]);
  const complete = context.load("/api/bootstrap?local=1", ["profile"]);
  respond("/api/bootstrap?local=1", placeholders);
  await complete;
  context.saveStateSnapshot();
  assert.deepEqual(plain(context.readStateSnapshot().data.body_history), { windows: { old: true } });
});

test("an area still loading keeps the shown snapshot instead of the bootstrap placeholders", async () => {
  const { context, state, respond, renders } = loader();
  state.data = { body_history: { windows: { old: true } }, profile: { name: "Ada" } };
  state.replaceDataOnLoad = true;
  context.markStateSnapshotShown(true);
  const placeholders = { state_versions: {}, profile: { name: "Ada" } };
  const loading = context.load("/api/bootstrap", ["body", "profile"]);
  respond("/api/bootstrap", placeholders);
  respond("/api/profile", { profile: { name: "Bea" } });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(plain([state.data.profile, state.data.body_history]), [{ name: "Bea" }, { windows: { old: true } }]);
  respond(BODY, { windows: { fresh: true } });
  await loading;
  assert.deepEqual(plain(state.data.body_history), { windows: { fresh: true } });
  assert.ok(renders.length >= 2);
});

test("after a privacy deletion, a loading area shows no data, not the deleted data", async () => {
  const { context, state, respond } = loader();
  context.markStateSnapshotShown(true);
  context.clearStateSnapshot();
  state.data = { body_history: { windows: { deleted: true } }, profile: { name: "Ada" } };
  state.replaceDataOnLoad = true;
  const loading = context.load("/api/bootstrap", ["body", "profile"]);
  respond("/api/bootstrap", { state_versions: {}, profile: {} });
  respond("/api/profile", { profile: {} });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(state.data.body_history, undefined);
  respond(BODY, { windows: {} });
  await loading;
});

test("a load reloads the open route view only with its first area render", async () => {
  const { context, state, respond } = loader();
  const reloads = [];
  context.render = (data, { reloadRoute = true } = {}) => { state.data = data; reloads.push(reloadRoute); };
  const loading = context.load("/api/bootstrap", ["body", "profile"]);
  respond("/api/bootstrap", { state_versions: {} });
  respond(BODY, { windows: {} });
  respond("/api/profile", { profile: {} });
  await loading;
  assert.deepEqual(reloads, [true, false]);
});

test("a later load without the failed area still stores that area from the shown snapshot", async () => {
  const { context, state, respond } = loader();
  state.data = { body_history: { windows: { old: true } }, profile: { name: "Ada" } };
  state.replaceDataOnLoad = true;
  context.markStateSnapshotShown(true);
  const placeholders = { state_versions: {}, profile: { name: "Ada" } };
  const start = context.load("/api/bootstrap", ["body", "profile"]);
  respond("/api/bootstrap", placeholders);
  respond("/api/profile", { profile: { name: "Bea" } });
  respond(BODY, Promise.reject(new Error("offline")));
  await start;
  const later = context.load("/api/bootstrap?local=1", ["profile"]);
  respond("/api/bootstrap?local=1", placeholders);
  await later;
  context.saveStateSnapshot();
  const stored = context.readStateSnapshot().data;
  assert.deepEqual(plain([stored.profile, stored.body_history]), [{ name: "Bea" }, { windows: { old: true } }]);
});

test("loaded state renders as real data, not as a placeholder", async () => {
  const { context, state, respond } = loader();
  const flags = [];
  context.render = (data) => { state.data = data; flags.push(state.replaceDataOnLoad); };
  state.replaceDataOnLoad = true;
  const loading = context.load("/api/bootstrap", ["body"]);
  respond("/api/bootstrap", { state_versions: {} });
  respond(BODY, { windows: {} });
  await loading;
  assert.deepEqual(flags, [false]);
});

const saveDelay = (context) => vm.runInContext("STATE_SNAPSHOT_SAVE_DELAY_MS", context) + 50;
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

test("each area is rendered and stored as soon as it arrives, without waiting for a slower one", async () => {
  const { context, state, renders, storage, respond } = loader();
  const loading = context.load("/api/bootstrap", ["profile", "body"]);
  respond("/api/bootstrap", { state_versions: { profile: 3, body: 4 } });
  respond("/api/profile", { profile: { name: "Ada" } });
  await wait(saveDelay(context));
  // The delayed body history is still open: the profile is shown and stored, versions only for it.
  assert.deepEqual(plain(state.data.profile), { name: "Ada" });
  assert.equal(state.data.body_history, undefined);
  assert.deepEqual(plain(state.data.state_versions), { profile: 3 });
  assert.deepEqual(plain(context.readStateSnapshot().data.profile), { name: "Ada" });
  assert.equal(storage.has("coach-state-snapshot"), true);
  respond(BODY, { windows: { "91d": {} } });
  await loading;
  assert.equal(state.data.state_versions.body, 4);
  assert.equal(renders.length, 2);
  await wait(saveDelay(context));
  const stored = context.readStateSnapshot().data;
  assert.deepEqual(plain([stored.profile, stored.body_history]), [{ name: "Ada" }, { windows: { "91d": {} } }]);
});

test("a partial startup is stored when the app is closed right after an area arrived", async () => {
  const { context, state, respond } = loader();
  const loading = context.load("/api/bootstrap", ["profile", "body"]);
  respond("/api/bootstrap", {});
  respond("/api/profile", { profile: { name: "Ada" } });
  await wait(0);
  assert.equal(state.initialStateLoaded, false);
  context.saveStateSnapshot();
  assert.deepEqual(plain(context.readStateSnapshot().data.profile), { name: "Ada" });
  respond(BODY, { windows: {} });
  await loading;
});

test("a failed area keeps its previous snapshot value while the others are stored early", async () => {
  const { context, state, respond } = loader();
  state.initialStateLoaded = true;
  state.data = { body_history: { windows: { old: true } }, profile: { name: "Ada" } };
  context.saveStateSnapshot();
  state.replaceDataOnLoad = true;
  const loading = context.load("/api/bootstrap", ["body", "profile"]);
  // The pending or failed body history has no placeholder in the bootstrap.
  respond("/api/bootstrap", { profile: { name: "Ada" } });
  respond("/api/profile", { profile: { name: "Bea" } });
  await wait(0);
  context.saveStateSnapshot();
  let stored = context.readStateSnapshot().data;
  assert.deepEqual(plain([stored.profile, stored.body_history]), [{ name: "Bea" }, { windows: { old: true } }]);
  respond(BODY, Promise.reject(new Error("offline")));
  await loading;
  context.saveStateSnapshot();
  stored = context.readStateSnapshot().data;
  assert.deepEqual(plain([stored.profile, stored.body_history]), [{ name: "Bea" }, { windows: { old: true } }]);
});

test("area responses of a replaced session or load are neither rendered nor stored", async () => {
  const { context, state, renders, storage, respond } = loader();
  const loading = context.load("/api/bootstrap", ["profile", "body"]);
  respond("/api/bootstrap", {});
  respond("/api/profile", { profile: { name: "Ada" } });
  await wait(0);
  assert.equal(renders.length, 1);
  state.sessionGeneration += 1;
  context.clearStateSnapshot();
  respond(BODY, { windows: {} });
  await loading;
  await wait(saveDelay(context));
  assert.equal(renders.length, 1);
  assert.equal(storage.size, 0);
});

test("a load replaced by a newer one does not render or store its late areas", async () => {
  const { context, state, renders, storage, respond } = loader();
  const loading = context.load("/api/bootstrap", ["body"]);
  respond("/api/bootstrap", {});
  await wait(0);
  state.loadSequence += 1;
  respond(BODY, { windows: { late: true } });
  await loading;
  await wait(saveDelay(context));
  assert.equal(renders.length, 0);
  assert.equal(storage.size, 0);
});

test("a failed start load still ends the loading screen", async () => {
  const { context, shell } = loader();
  shell.loading = true;
  let finished = 0;
  context.finishAppShellLoading = () => { finished += 1; };
  context.showStateLoadFailure = () => {};
  context.api = () => Promise.reject(new Error("offline"));
  await context.load("/api/bootstrap?local=1", ["body"]);
  assert.equal(finished, 1);
});

test("the Coach messages an earlier version stored on the device are removed at the start", () => {
  const storage = new Map([["coach-chat-cache", "{\"messages\":[{\"id\":1}]}"], ["coach-state-snapshot", "{}"]]);
  loader({ storage });
  assert.deepEqual([...storage.keys()], ["coach-state-snapshot"]);
});

// Starts the next app version from a snapshot stored by the previous one, as the
// "Update wird verarbeitet…" start does: the snapshot is not shown and the
// bootstrap's placeholders replace all data.
async function updateStart(storedData, bodyResponse) {
  const previous = loader({ asset: "/state-loader.js?v=1" });
  previous.state.initialStateLoaded = true;
  previous.state.data = storedData;
  previous.context.saveStateSnapshot();
  const updated = loader({ storage: previous.storage, asset: "/state-loader.js?v=2" });
  assert.equal(updated.context.readStateSnapshot().updated, true);
  updated.state.replaceDataOnLoad = true;
  const loading = updated.context.load("/api/bootstrap", ["profile", "body"]);
  updated.respond("/api/bootstrap", { state_versions: {}, profile: {} });
  updated.respond("/api/profile", { profile: { name: "Bea" } });
  updated.respond(BODY, bodyResponse);
  await loading;
  return updated;
}

test("after an app update a failed area keeps its stored data", async () => {
  const { context } = await updateStart(
    { profile: { name: "Ada" }, body_history: { windows: { old: true } } },
    Promise.reject(new Error("offline")),
  );
  context.saveStateSnapshot();
  const snapshot = context.readStateSnapshot();
  assert.equal(snapshot.updated, false);
  assert.deepEqual(plain([snapshot.data.profile, snapshot.data.body_history]), [{ name: "Bea" }, { windows: { old: true } }]);
});

test("after an app update a later load without the failed area keeps its stored data", async () => {
  const { context, respond } = await updateStart(
    { profile: { name: "Ada" }, body_history: { windows: { old: true } } },
    Promise.reject(new Error("offline")),
  );
  context.saveStateSnapshot();
  const later = context.load("/api/bootstrap?local=1", ["profile"]);
  respond("/api/bootstrap?local=1", { state_versions: {}, profile: {} });
  await later;
  context.saveStateSnapshot();
  const stored = context.readStateSnapshot().data;
  assert.deepEqual(plain([stored.body_history, stored.profile]), [{ windows: { old: true } }, { name: "Bea" }]);
});

test("a finished load chain checks a held update reload once it is no longer loading", async () => {
  const { context, respond, updateChecks } = loader();
  const loading = context.load("/api/bootstrap", ["body"]);
  respond("/api/bootstrap", { state_versions: {} });
  respond(BODY, { windows: {} });
  await loading;
  assert.deepEqual(updateChecks, [null]);
});

test("after an app update a loaded area stores its fresh data", async () => {
  const { context } = await updateStart(
    { profile: { name: "Ada" }, body_history: { windows: { old: true } } },
    { windows: { fresh: true } },
  );
  context.saveStateSnapshot();
  assert.deepEqual(plain(context.readStateSnapshot().data.body_history), { windows: { fresh: true } });
});

// The real showLogin, logout, api and bootstrapAuth run on top of the loader, so the device
// data is cleared by the code paths that the athlete's logout, a 401 and a start trigger.
function deviceSession(request) {
  const harness = { ...loader(), loginErrors: [] };
  const { context, state } = harness;
  const sessionWrites = [];
  const elements = {};
  const element = () => ({ attributes: {}, classList: { add() {}, remove() {} }, setAttribute() {}, removeAttribute() {}, close() {}, value: "" });
  state.stateEventRefreshAreas = new Set();
  Object.assign(context, {
    DOMException, AbortController,
    AppApi: { request },
    sessionStorage: { getItem: () => null, setItem: (key) => sessionWrites.push(key), removeItem() {} },
    $: (selector) => (selector === "#appShell" ? harness.shell : (elements[selector] ??= element())),
    cancelBootstrapRetry() {},
    disconnectStateEvents() {}, resetNutritionView() {}, clearAnalysisReportCache() {},
    showAccessibleDialog() {}, renderConnectivityStatus() {}, renderMaintenanceStatus() {},
    retryBootstrapAuth() {}, showAppShellLoading() {}, runCaptureShortcut() {},
    confirmDiscardChanges: async () => true, requestConfirmation: async () => true,
    outboxLossNote: () => "", clearOutbox: async () => {},
    toast() {}, setLoginError(message) { harness.loginErrors.push(message); },
  });
  extractFunctions("auth.js", ["showLogin", "showStateSnapshot", "bootstrapAuth", "logout", "login", "loginErrorMessage"], context);
  extractFunctions("shared.js", ["api", "sessionEndedError"], context);
  return { ...harness, elements, sessionWrites };
}

const DEVICE_KEYS = ["coach-state-snapshot", "coach-view-cache"];

// Fills the device with a snapshot and a view read, as a running session does.
function storeDeviceData({ context, state, storage }) {
  state.initialStateLoaded = true;
  state.data = { planned: [{ id: "p1" }] };
  context.saveStateSnapshot();
  context.rememberViewCache("/api/nutrition/week", { days: [1] }, 0);
  state.data = null;
  state.initialStateLoaded = false;
  assert.deepEqual([...storage.keys()].sort(), DEVICE_KEYS);
}

const httpFailure = (status) => Object.assign(new Error("Fehler"), { status, reason: "http_error" });

test("logout clears the device data once the server confirmed it, and a failed logout keeps it", async () => {
  let outcome = httpFailure(500);
  const device = deviceSession(async () => { if (outcome) throw outcome; return {}; });
  storeDeviceData(device);
  await device.context.logout();
  assert.deepEqual([...device.storage.keys()].sort(), DEVICE_KEYS);
  outcome = null;
  await device.context.logout();
  assert.equal(device.storage.size, 0);
  assert.equal(device.context.readStateSnapshot(), null);
});

test("a 401 clears the device data and the session that asked ends", async () => {
  const device = deviceSession(async (_path, _options, onUnauthorized) => { onUnauthorized(); throw httpFailure(401); });
  storeDeviceData(device);
  await assert.rejects(device.context.api("/api/plan"), { status: 401 });
  assert.equal(device.storage.size, 0);
  assert.equal(device.state.sessionGeneration, 1);
});

test("an unauthenticated start clears the stored data that it showed, an unreachable server keeps it", async () => {
  const device = deviceSession(async () => ({ authenticated: false }));
  storeDeviceData(device);
  await device.context.bootstrapAuth();
  assert.equal(device.renders.length, 1);
  assert.equal(device.storage.size, 0);
  const offline = deviceSession(async () => { throw Object.assign(new Error("offline"), { status: 0 }); });
  storeDeviceData(offline);
  await offline.context.bootstrapAuth();
  assert.equal(offline.renders.length, 1);
  assert.deepEqual([...offline.storage.keys()].sort(), DEVICE_KEYS);
});

test("the typed password, the session and the CSRF token never reach device storage", async () => {
  const typedLogin = "fixture-typed-login";
  const sent = [];
  const device = deviceSession(async (path, options) => {
    sent.push(path);
    if (path === "/api/login") assert.equal(JSON.parse(options.body).password, typedLogin);
    return { "/api/bootstrap": { state_versions: {} }, "/api/body/history": { windows: {} } }[path] || {};
  });
  const { context, state, storage, elements, sessionWrites } = device;
  context.document.cookie = "ic_session=session-secret; ic_csrf=csrf-secret";
  context.loadInitialState = async () => {
    await context.load("/api/bootstrap", ["body"]);
    state.initialStateLoaded = true;
    context.saveStateSnapshot();
  };
  elements["#loginPassword"] = { value: typedLogin, attributes: {}, setAttribute() {}, removeAttribute() {} };
  await context.login({ preventDefault() {} });
  assert.deepEqual([sent[0], device.loginErrors], ["/api/login", [""]]);
  assert.ok(storage.has("coach-state-snapshot"));
  for (const [key, value] of storage) {
    assert.ok(DEVICE_KEYS.includes(key), key);
    for (const secret of [typedLogin, "session-secret", "csrf-secret"]) assert.ok(!value.includes(secret), `${key} holds a secret`);
  }
  assert.deepEqual(sessionWrites, []);
  assert.equal(elements["#loginPassword"].value, "");
});
