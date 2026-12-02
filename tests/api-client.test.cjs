const assert = require("node:assert/strict");
const { test } = require("node:test");
const { loadPublicScript } = require("./frontend-harness.cjs");

const json = (body, status = 200, headers = {}) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });

// Loads public/api.js with a scripted fetch; every timer the client arms is recorded.
function client(respond = () => json({ ok: true })) {
  const delays = [];
  const requests = [];
  const context = loadPublicScript("api.js", {
    AbortController, Headers, Event, Response, clearTimeout() {},
    setTimeout(_callback, delay) { delays.push(delay); return delay; },
    document: { cookie: "theme=dark; ic_csrf=token-1" },
    fetch: async (path, init) => { requests.push({ path, init }); return respond(path, init); },
  });
  return { api: context.AppApi, delays, requests };
}

test("the client exposes one frozen surface", () => {
  const { api } = client();
  assert.ok(Object.isFrozen(api));
  assert.deepEqual(Object.keys(api).sort(), ["download", "messageForReason", "request", "responseError", "settled", "stream"]);
});

test("settled waits for every request in flight, a failed one too (#2966)", async () => {
  const pending = [];
  const { api } = client((path) => new Promise((resolve) => pending.push(() => resolve(path.endsWith("fail") ? json({}, 500) : json({ ok: true })))));
  let done = false;
  await api.settled();
  const first = api.request("/api/bootstrap");
  const second = api.request("/api/fail").catch(() => null);
  const waited = api.settled().then(() => { done = true; });
  await new Promise((resolve) => setImmediate(resolve));
  pending.shift()();
  await first;
  assert.equal(done, false, "one read is still in flight");
  pending.shift()();
  await second;
  await waited;
  assert.equal(done, true);
});

test("each call arms its own timeout, and an explicit timeout wins", async () => {
  const { api, delays } = client(() => json({ ok: true }));
  await api.request("/api/profile");
  await api.request("/api/coach/actions/execute", { method: "POST" });
  await api.request("/api/bootstrap", { timeoutMs: 90_000 });
  assert.deepEqual(delays, [25_000, 55_000, 90_000]);
  const downloads = client(() => new Response("file"));
  await downloads.api.download("/api/logs/download");
  assert.deepEqual(downloads.delays, [25_000]);
});

test("a timeout that ends the body read is a timeout; an unreadable body is not JSON (#4507)", async () => {
  const aborted = { ok: true, status: 200, headers: new Headers(), json: async () => { throw new DOMException("aborted", "AbortError"); } };
  const late = await client(() => aborted).api.request("/api/analysis/refresh", { method: "POST" }).catch((caught) => caught);
  assert.equal(late.message, "Der Server antwortet nicht innerhalb von 25 Sekunden.");
  const unreadable = await client(() => new Response("<html>", { status: 200 })).api.request("/api/profile").catch((caught) => caught);
  assert.equal(unreadable.reason, "invalid_json");
  assert.match(unreadable.message, /JSON erwartet/);
});

test("a state-changing request carries the CSRF token, a read does not", async () => {
  const { api, requests } = client();
  await api.request("/api/profile");
  await api.request("/api/profile", { method: "PUT", body: "{}" });
  assert.equal(requests[0].init.headers.get("X-CSRF-Token"), null);
  assert.equal(requests[1].init.headers.get("X-CSRF-Token"), "token-1");
  assert.equal(requests[1].init.credentials, "same-origin");
});

test("an upstream failure shows its own German message and never the upstream text", async () => {
  const reasons = ["upstream_auth", "upstream_rate_limited", "upstream_unavailable", "upstream_rejected", "upstream_not_found"];
  const messages = new Set();
  for (const reason of reasons) {
    const { api } = client(() => json({ error: "Raw upstream body with secret-token", reason }, 502));
    const error = await api.request("/api/sync").catch((caught) => caught);
    assert.equal(error.reason, reason);
    assert.match(error.message, /externen? Dienst|Ressource/);
    assert.ok(!error.message.includes("secret-token"));
    messages.add(error.message);
  }
  assert.equal(messages.size, reasons.length);
  assert.equal(client().api.messageForReason("upstream_auth"), [...messages][0]);
});

test("a missing resource asks the athlete to check it, with the server reason when there is one", async () => {
  const withReason = client(() => json({ error: "Training nicht gefunden." }, 404));
  const error = await withReason.api.request("/api/library/1").catch((caught) => caught);
  assert.equal(error.message, "Training nicht gefunden. Bitte prüfen, ob die Ressource noch verfügbar ist.");
  const without = client(() => json({}, 404));
  const bare = await without.api.request("/api/library/1").catch((caught) => caught);
  assert.equal(bare.message, "Die angeforderte Ressource wurde nicht gefunden. Bitte die Adresse prüfen.");
  assert.equal(bare.status, 404);
});
