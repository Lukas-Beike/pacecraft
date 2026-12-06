const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, FakeElement, fakeDocument } = require("./frontend-harness.cjs");

function abortError() {
  return Object.assign(new Error("Session ended"), { name: "AbortError" });
}

function httpError(status, message = "Fehler") {
  return Object.assign(new Error(message), { status, reason: "http_error" });
}

// ---- F3: logout keeps the app open unless the server confirmed the logout ----

function logoutHarness(api) {
  const counts = { showLogin: 0, clearOutbox: 0 };
  const toasts = [];
  const context = extractFunctions("auth.js", ["logout"], {
    confirmDiscardChanges: async () => true,
    requestConfirmation: async () => true,
    outboxLossNote: () => "",
    clearOutbox: async () => { counts.clearOutbox += 1; },
    api,
    showLogin() { counts.showLogin += 1; },
    toast(message, error = false) { toasts.push({ message, error }); },
  });
  return { context, counts, toasts };
}

test("logout shows the login screen after the server confirmed the logout", async () => {
  const calls = [];
  const { context, counts, toasts } = logoutHarness(async (path) => { calls.push(path); return {}; });
  await context.logout();
  assert.deepEqual(calls, ["/api/logout"]);
  assert.equal(counts.showLogin, 1);
  assert.equal(counts.clearOutbox, 1);
  assert.deepEqual(toasts, []);
});

test("a failed logout request keeps the app open, reports the error and allows a retry", async () => {
  const { context, counts, toasts } = logoutHarness(async () => { throw httpError(500, "Serverfehler"); });
  await context.logout();
  assert.equal(counts.showLogin, 0);
  assert.equal(counts.clearOutbox, 0, "an unconfirmed logout keeps the outbox");
  assert.deepEqual(toasts, [{ message: "Abmelden fehlgeschlagen. Bitte erneut versuchen.", error: true }]);
});

test("a network failure during logout does not show the login screen", async () => {
  const { context, counts, toasts } = logoutHarness(async () => { throw Object.assign(new Error("offline"), { status: 0 }); });
  await context.logout();
  assert.equal(counts.showLogin, 0);
  assert.equal(toasts.length, 1);
  assert.equal(toasts[0].error, true);
});

test("logout after a 401 or an ended session stays silent because api() already showed the login", async () => {
  for (const failure of [httpError(401, "Deine Sitzung ist abgelaufen."), abortError()]) {
    const { context, counts, toasts } = logoutHarness(async () => { throw failure; });
    await context.logout();
    assert.equal(counts.showLogin, 0);
    assert.deepEqual(toasts, []);
  }
});

test("the session-ended abort is German, marked, and never toasted", () => {
  const rendered = [];
  const node = { replaceChildren(...args) { rendered.push(args); }, querySelector: () => null, append() {}, setAttribute() {} };
  const context = extractFunctions("shared.js", ["SESSION_ENDED_MESSAGE", "sessionEndedError", "isSessionEndedError", "toast"], {
    DOMException,
    $: () => node,
    document: fakeDocument(),
    clearTimeout() {},
    setTimeout() {},
    hideToast() {},
  });
  const error = context.sessionEndedError();
  assert.equal(error.name, "AbortError");
  assert.equal(context.isSessionEndedError(error), true);
  assert.equal(context.isSessionEndedError(abortError()), false);
  assert.doesNotMatch(error.message, /Session ended/);
  context.toast(error.message, true);
  assert.deepEqual(rendered, []);
});

// ---- toasts: an error stays long enough to read and can be dismissed ----

function toastHarness() {
  const document = fakeDocument();
  const node = document.querySelector("#toast");
  node.querySelector = (selector) => node.children.find((child) => child.className === selector.slice(1)) || null;
  const timers = [];
  const context = extractFunctions("shared.js", ["SESSION_ENDED_MESSAGE", "hideToast", "toast"], {
    document,
    $: (selector) => document.querySelector(selector),
    setTimeout: (handler, delay) => { timers.push({ handler, delay }); return timers.length; },
    clearTimeout() {},
  });
  return { context, node, timers };
}

test("an error toast is an assertive alert with a labelled close button and lasts eight seconds", () => {
  const { context, node, timers } = toastHarness();
  context.toast("Speichern fehlgeschlagen", true);
  assert.equal(node.className, "toast show error");
  assert.deepEqual([node.attributes.role, node.attributes["aria-live"]], ["alert", "assertive"]);
  const close = node.children.find((child) => child.className === "toast-close");
  assert.equal(close.attributes["aria-label"], "Meldung schließen");
  assert.equal(timers.at(-1).delay, 8000);
  close.fire("click");
  assert.equal(node.className, "toast");
  assert.equal(close.inert, true);
});

test("a normal toast is a polite status without a close button and lasts three seconds", () => {
  const { context, node, timers } = toastHarness();
  context.toast("Gespeichert");
  assert.equal(node.className, "toast show");
  assert.deepEqual([node.attributes.role, node.attributes["aria-live"]], ["status", "polite"]);
  assert.equal(node.children.length, 1);
  assert.equal(timers.at(-1).delay, 3000);
});

// ---- scroll regions: keyboard users can reach a table that scrolls sideways ----

test("a horizontally scrolling table region is focusable and named", () => {
  const { makeScrollRegionFocusable } = extractFunctions("shared.js", ["makeScrollRegionFocusable"]);
  const region = new FakeElement("div");
  assert.equal(makeScrollRegionFocusable(region, "Runden dieser Einheit"), region);
  assert.equal(region.tabIndex, 0);
  assert.deepEqual([region.attributes.role, region.attributes["aria-label"]], ["region", "Runden dieser Einheit"]);
});
