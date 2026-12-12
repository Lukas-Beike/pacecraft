const assert = require("node:assert/strict");
const vm = require("node:vm");
const { test } = require("node:test");
const { extractFunctions, loadPublicScript } = require("./frontend-harness.cjs");

// The cadence constants of the sync status poll.
const SYNC_POLL_CONSTANTS = ["SYNC_POLL_ACTIVE_MS", "SYNC_POLL_IDLE_MS", "SYNC_POLL_RETRY_MS"];

const BOOTSTRAP = "/api/bootstrap?local=1";
const tick = () => new Promise((resolve) => setImmediate(resolve));

// A manual clock: timers only fire when advance() moves it.
function fakeClock() {
  let now = 0;
  let sequence = 0;
  const timers = new Map();
  const add = (fn, ms, repeat) => {
    const id = ++sequence;
    timers.set(id, { fn, at: now + ms, repeat: repeat ? ms : null });
    return id;
  };
  return {
    get now() { return now; },
    setTimeout: (fn, ms = 0) => add(fn, ms, false),
    setInterval: (fn, ms) => add(fn, ms, true),
    clear: (id) => { timers.delete(id); },
    pending: () => timers.size,
    async advance(ms) {
      const target = now + ms;
      for (;;) {
        const due = [...timers.entries()].filter(([, timer]) => timer.at <= target).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        const [id, timer] = due;
        now = Math.max(now, timer.at);
        if (timer.repeat) timer.at += timer.repeat;
        else timers.delete(id);
        timer.fn();
        await tick();
      }
      now = target;
    },
  };
}

function frontend({ eventSource = false } = {}) {
  const clock = fakeClock();
  const calls = [];
  const pending = [];
  const auto = new Map();
  const sources = [];
  const bootstrap = { state_versions: {} };
  const shell = { classList: { contains: () => false, add() {}, remove() {} } };
  const statusElements = {};
  const statusUpdates = [];
  const bodies = {
    [BOOTSTRAP]: () => ({ ...bootstrap }),
    "/api/body/history": () => ({ windows: {} }),
    "/api/profile": () => ({ profile: {} }),
  };
  class FakeEventSource {
    constructor(url) {
      this.url = url;
      this.listeners = {};
      this.closed = false;
      sources.push(this);
    }
    addEventListener(name, listener) { this.listeners[name] = listener; }
    close() { this.closed = true; }
  }
  const context = loadPublicScript(["state.js", "state-loader.js", "sync-status.js"], {
    crypto: { randomUUID: () => "test" },
    document: { scripts: [], currentScript: { src: "" }, visibilityState: "visible" },
    navigator: { onLine: true },
    replayOutbox() {},
    performance: { now: () => clock.now },
    Date: { now: () => clock.now, parse: Date.parse },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    AppApi: { messageForReason: () => "" },
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clear,
    setInterval: clock.setInterval,
    clearInterval: clock.clear,
    $: (selector) => (selector === "#appShell" ? shell : statusElements[selector] || null),
    finishAppShellLoading() {},
    renderSettings() {},
    updateStatusSources(changes) { statusUpdates.push(changes); },
    AppRouter: { baseRoute: () => "nutrition" },
    retryBootstrapAuth() {},
    runCaptureShortcut() {},
    syncPushSubscription() {},
    reloadForUpdateWhenSafe() {},
    api(requestPath) {
      calls.push(requestPath);
      if (auto.has(requestPath)) return Promise.resolve(auto.get(requestPath));
      return new Promise((resolve, reject) => pending.push({ path: requestPath, resolve, reject }));
    },
    ...(eventSource ? { EventSource: FakeEventSource } : {}),
  });
  extractFunctions("shared.js", SYNC_POLL_CONSTANTS, context);
  extractFunctions("connection-status.js", ["connectionsShown"], context);
  const state = vm.runInContext("state", context);
  context.render = (data) => { state.data = data; };
  state.data = { provider_ids: { garmin: "garmin" }, state_versions: {} };
  // Answers the requests in flight once, so a follow-up load stays observable.
  const respondOnce = async () => {
    await tick();
    pending.splice(0).forEach((request) => request.resolve(bodies[request.path]?.() ?? {}));
    await tick();
  };
  const settle = async () => {
    for (let round = 0; round < 10; round += 1) {
      await respondOnce();
      if (!pending.length) break;
    }
  };
  const count = (requestPath) => calls.filter((call) => call === requestPath).length;
  return { context, state, clock, calls, pending, auto, sources, bootstrap, statusElements, statusUpdates, respondOnce, settle, count };
}

const event = (type, payload = {}, lastEventId = "") => ({ type, data: JSON.stringify(payload), lastEventId });

test("sync status refreshes Yazio only while the connections panel is shown", () => {
  const app = frontend();
  const panel = { open: true };
  app.context.connectionsShown = () => panel.open;
  let checks = 0;
  app.context.loadYazioStatus = async () => { checks += 1; };
  app.context.handleSyncStatus({ running: false });
  assert.equal(checks, 1);
  panel.open = false;
  app.context.handleSyncStatus({ running: false });
  assert.equal(checks, 1);
});

test("reloads requested during a load run as one follow-up", async () => {
  const app = frontend();
  const first = app.context.load(BOOTSTRAP, ["profile"]);
  await tick();
  assert.equal(app.count(BOOTSTRAP), 1);
  for (let index = 0; index < 5; index += 1) app.context.load(BOOTSTRAP, ["profile", "body"]);
  await tick();
  assert.equal(app.count(BOOTSTRAP), 1);
  await app.respondOnce();
  await app.respondOnce();
  assert.equal(app.count(BOOTSTRAP), 2);
  await app.settle();
  await first;
  assert.equal(app.count(BOOTSTRAP), 2);
  assert.equal(app.count("/api/profile"), 2);
  assert.equal(app.count("/api/body/history"), 1);
});

test("a server version that is already requested is not requested again", async () => {
  const app = frontend();
  app.state.data.state_versions = { profile: 1 };
  app.bootstrap.state_versions = { profile: 2 };
  const status = () => ({ running: false, state_versions: { profile: 2 } });
  app.context.handleSyncStatus(status());
  await tick();
  for (let index = 0; index < 4; index += 1) app.context.handleSyncStatus(status());
  await tick();
  assert.equal(app.count(BOOTSTRAP), 1);
  assert.equal(app.state.data.state_versions.profile, 1, "a requested version is only recorded by its load");
  await app.settle();
  assert.equal(app.state.data.state_versions.profile, 2);
  assert.deepEqual(JSON.parse(JSON.stringify(app.state.requestedStateVersions)), {});
  app.context.handleSyncStatus(status());
  await app.settle();
  assert.equal(app.count(BOOTSTRAP), 1);
});

test("state events replayed before the first ready do not reload the loaded app", async () => {
  const app = frontend();
  app.context.handleStateEvent(event("reset", {}, "1"));
  app.context.handleStateEvent(event("sync", { status: "changed" }, "2"));
  app.context.handleStateEvent(event("provider", { area: "body" }, "3"));
  await app.clock.advance(1_000);
  assert.equal(app.calls.length, 0);
  app.context.handleStateEvent(event("ready", { latest_event_id: 3 }));
  assert.equal(app.state.stateEventLastId, 3);
  assert.equal(app.state.stateEventBaselined, true);
  app.context.handleStateEvent(event("provider", { status: "loading" }, "4"));
  app.context.handleStateEvent(event("sync", { status: "completed" }, "5"));
  app.context.handleStateEvent(event("provider", { area: "body" }, "6"));
  await app.clock.advance(400);
  await app.settle();
  assert.equal(app.count(BOOTSTRAP), 1);
  assert.equal(app.count("/api/body/history"), 1);
  assert.equal(app.count("/api/profile"), 0, "the profile has no event of its own");
});

test("a reconnect after the app was loaded replays the events it missed", async () => {
  const app = frontend({ eventSource: true });
  app.context.connectStateEvents();
  app.sources[0].listeners.ready(event("ready", { latest_event_id: 7 }));
  app.sources[0].onerror();
  assert.equal(app.sources[0].closed, true);
  await app.clock.advance(1_000);
  assert.equal(app.sources.length, 2);
  assert.match(app.sources[1].url, /since=7$/);
  app.sources[1].listeners.sync(event("sync", { status: "completed" }, "8"));
  await app.clock.advance(400);
  await app.settle();
  assert.equal(app.count(BOOTSTRAP), 1);
});

const AREAS_OF_RESET = ["body", "profile"];
const AREA_READS = {
  body: "/api/body/history",
  profile: "/api/profile",
};

test("a changed server version reloads the areas that show it", () => {
  const app = frontend();
  const areasOf = (versions) => [...app.context.changedSyncAreas(versions)].sort();
  assert.deepEqual(areasOf({ garmin: 1 }), ["body"]);
  // A weight or body fat saved on another device moves the observation marker.
  assert.deepEqual(areasOf({ performance: 1 }), ["body"]);
  assert.deepEqual(areasOf({ profile: 1 }), ["body", "profile"]);
  // The versions of removed areas reload nothing.
  assert.deepEqual(areasOf({ checkins: 1, library: 1, plan: 1 }), []);
  // A version the page already shows reloads nothing.
  app.state.data.state_versions = { profile: 1 };
  assert.deepEqual(areasOf({ profile: 1 }), []);
});

test("a reset event after the first ready reloads every area and the start data", async () => {
  const app = frontend();
  app.context.handleStateEvent(event("ready", { latest_event_id: 1 }));
  app.context.handleStateEvent(event("reset", {}, "2"));
  await app.clock.advance(400);
  await app.settle();
  assert.equal(app.count(BOOTSTRAP), 1);
  for (const area of AREAS_OF_RESET) assert.equal(app.count(AREA_READS[area]), 1, area);
});

test("the sync status is read every 1.5 seconds while a sync runs and slowly when idle", async () => {
  const app = frontend();
  app.context.AbortController = AbortController;
  const STATUS = "/api/sync/status";
  app.auto.set(STATUS, { running: true, state_versions: {} });
  app.context.setupSyncStatusMonitoring();
  await app.clock.advance(0);
  assert.equal(app.count(STATUS), 1);
  await app.clock.advance(1_500);
  assert.equal(app.count(STATUS), 2);
  await app.clock.advance(3_000);
  assert.equal(app.count(STATUS), 4);
  app.auto.set(STATUS, { running: false, state_versions: {} });
  await app.clock.advance(1_500);
  assert.equal(app.count(STATUS), 5);
  await app.clock.advance(59_000);
  assert.equal(app.count(STATUS), 5, "an idle app waits a minute");
  await app.clock.advance(1_000);
  assert.equal(app.count(STATUS), 6);
});

test("the start reads the local bootstrap with every area", async () => {
  const app = frontend();
  app.state.initialStateLoaded = true;
  const starting = app.context.loadInitialState();
  assert.equal(app.state.initialStateLoaded, false, "the start is not loaded while it reads");
  await app.settle();
  await starting;
  assert.equal(app.count(BOOTSTRAP), 1);
  for (const area of AREAS_OF_RESET) assert.equal(app.count(AREA_READS[area]), 1, area);
  assert.equal(app.state.initialStateLoaded, true);
});

test("a session that ended while the start was reading leaves the start unloaded", async () => {
  const app = frontend();
  const starting = app.context.loadInitialState();
  await app.clock.advance(0);
  app.state.sessionGeneration += 1;
  await app.settle();
  await starting;
  assert.equal(app.state.initialStateLoaded, false);
});
