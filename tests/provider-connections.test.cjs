const assert = require("node:assert/strict");
const vm = require("node:vm");
const { test } = require("node:test");
const { extractFunctions, fakeDocument, FakeElement, loadPublicScript } = require("./frontend-harness.cjs");

const {
  CREDENTIAL_FORMS,
  credentialFieldIds,
  credentialFormIds,
  credentialNeedsPassword,
  credentialPasswordIds,
  credentialSavePayload,
  credentialSourceView,
  garminCardView,
  garminOwnWorkoutsView,
} = require("../public/provider-connections.js");

// Loads the real provider-connections.js into a vm context. Every element is created on
// demand, so each test reads the same DOM state the renderer wrote. The API stub records
// each request; the server's answer is supplied per test through setApi.
function loadProviderConnections() {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) {
      elements.set(id, { id, value: "", textContent: "", className: "", dataset: {}, hidden: false, disabled: false, addEventListener() {}, replaceChildren() {} });
    }
    return elements.get(id);
  };
  const calls = [];
  const confirmations = [];
  const toasts = [];
  const providerCheckCalls = [];
  let apiHandler = async () => ({});
  let loadedData = {};
  const context = {
    $: (selector) => element(selector.replace(/^#/, "")),
    document: { querySelector: (selector) => element(selector.replace(/^#/, "")), querySelectorAll: () => [] },
    api: (requestPath, options = {}) => {
      calls.push({ path: requestPath, method: options.method || "GET", body: options.body });
      return apiHandler(requestPath, options);
    },
    load: async () => {
      context.state.data = loadedData;
      vm.runInContext("renderProviderCredentials(state.data)", context);
    },
    state: { data: {} },
    toast: (message, isError = false) => toasts.push({ message, isError }),
    requestConfirmation: async (message, options) => {
      confirmations.push({ message, title: options?.title });
      return context.confirmAnswer;
    },
    confirmAnswer: true,
    invalidateProviderChecks: () => { providerCheckCalls.push("invalidate"); },
    loadProviderChecks: async () => { providerCheckCalls.push("load"); },
  };
  loadPublicScript(["connection-status.js", "provider-connections.js"], context);
  const fn = (name) => vm.runInContext(name, context);
  return {
    context,
    calls,
    confirmations,
    toasts,
    element,
    elements,
    fn,
    providerCheckCalls,
    setApi(handler) { apiHandler = handler; },
    setData(data) {
      loadedData = data;
      context.state.data = data;
      vm.runInContext("renderProviderCredentials(state.data)", context);
    },
    // The server state that the next reload will show.
    setLoadedData(data) { loadedData = data; },
  };
}

const event = () => ({ preventDefault() {} });

const statusFields = {
  openai_api_key: { source: "db", configured: true },
  openai_base_url: { source: "env", configured: true, value: "https://example.test/v1" },
  intervals_api_key: { source: "none", configured: false },
  intervals_athlete_id: { source: "db", configured: true, value: "i123" },
  wahoo_client_id: { source: "env", configured: true, value: "wahoo-id" },
  wahoo_client_secret: { source: "none", configured: false },
};

test("badges show the source and only stored values offer removal", () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { fields: statusFields, garmin_connection: { connected: true, source: "db" } } });
  const badge = (field) => harness.element(credentialFieldIds(field).source);
  const clear = (field) => harness.element(credentialFieldIds(field).clear);

  assert.equal(badge("openai_api_key").textContent, "In der App gespeichert");
  assert.equal(badge("openai_api_key").className, "credential-source is-db");
  assert.equal(badge("openai_base_url").textContent, "Server-Einstellung");
  assert.equal(badge("openai_base_url").className, "credential-source is-env");
  assert.equal(badge("intervals_api_key").textContent, "Nicht eingerichtet");
  assert.equal(badge("intervals_api_key").className, "credential-source is-none");

  assert.equal(clear("openai_api_key").hidden, false);
  assert.equal(clear("openai_base_url").hidden, true);
  assert.equal(clear("intervals_api_key").hidden, true);
});

test("visible fields show the current value and secrets never do", () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { fields: statusFields } });
  const current = (field) => harness.element(credentialFieldIds(field).current).textContent;

  assert.equal(current("openai_base_url"), "Aktuell: https://example.test/v1");
  assert.equal(current("intervals_athlete_id"), "Aktuell: i123");
  assert.equal(current("wahoo_client_id"), "Aktuell: wahoo-id");
  assert.equal(current("openai_api_key"), "");
  assert.equal(current("wahoo_client_secret"), "");
});

test("re-rendering from polling never writes input values", () => {
  const harness = loadProviderConnections();
  harness.element("cred-openai_api_key").value = "typed-but-unsaved";
  harness.setData({ credentials: { fields: statusFields } });
  harness.setData({ credentials: { fields: statusFields } });
  assert.equal(harness.element("cred-openai_api_key").value, "typed-but-unsaved");
});

test("saving sends only non-blank values and leaves no secret in the DOM", async () => {
  const harness = loadProviderConnections();
  const secret = "sk-test-secret-1234567890";
  harness.setData({ credentials: { fields: statusFields } });
  harness.element("cred-openai_api_key").value = `  ${secret}  `;
  harness.element("cred-openai_base_url").value = "   ";
  harness.setApi(async () => ({ fields: statusFields }));

  await harness.fn("saveProviderCredentials")(event(), "openai");

  assert.equal(harness.calls.length, 1);
  assert.equal(harness.calls[0].path, "/api/settings/credentials");
  assert.equal(harness.calls[0].method, "PUT");
  assert.deepEqual(JSON.parse(harness.calls[0].body), { openai_api_key: secret });
  assert.equal(harness.element("cred-openai_api_key").value, "");
  assert.equal(harness.element("cred-openai_base_url").value, "");
  for (const el of harness.elements.values()) {
    assert.ok(!String(el.value).includes(secret), `value of ${el.id} holds the secret`);
    assert.ok(!String(el.textContent).includes(secret), `text of ${el.id} holds the secret`);
  }
  assert.equal(harness.toasts.at(-1).message, "Zugangsdaten gespeichert");
});

test("only the model provider base URLs and the Wahoo client settings need the app password", () => {
  assert.equal(credentialNeedsPassword({ openai_base_url: "https://proxy.example.test/v1" }), true);
  assert.equal(credentialNeedsPassword({ anthropic_base_url: "https://claude-proxy.example.test" }), true);
  assert.equal(credentialNeedsPassword({ anthropic_api_key: "key" }), false);
  assert.equal(credentialNeedsPassword({ wahoo_client_id: "id" }), true);
  assert.equal(credentialNeedsPassword({ wahoo_client_secret: "secret" }), true);
  assert.equal(credentialNeedsPassword({ openai_api_key: "key", intervals_athlete_id: "i1" }), false);
  assert.equal(credentialNeedsPassword({}), false);
});

test("the password input appears only while a protected field is filled in", () => {
  const harness = loadProviderConnections();
  const row = harness.element(credentialPasswordIds("openai").row);
  harness.element("cred-openai_api_key").value = "sk-plain";
  harness.fn("syncCredentialPasswordRow")("openai");
  assert.equal(row.hidden, true);
  harness.element("cred-openai_base_url").value = "https://proxy.example.test/v1";
  harness.fn("syncCredentialPasswordRow")("openai");
  assert.equal(row.hidden, false);
  harness.element(credentialPasswordIds("openai").input).value = "typed";
  harness.element("cred-openai_base_url").value = "";
  harness.fn("syncCredentialPasswordRow")("openai");
  assert.equal(row.hidden, true);
  assert.equal(harness.element(credentialPasswordIds("openai").input).value, "");
});

test("a protected save without the password sends nothing and keeps the entries", async () => {
  for (const provider of ["openai", "anthropic"]) {
    const harness = loadProviderConnections();
    harness.setData({ credentials: { fields: statusFields } });
    harness.element(`cred-${provider}_base_url`).value = "https://proxy.example.test";

    await harness.fn("saveProviderCredentials")(event(), provider);

    assert.equal(harness.calls.length, 0);
    assert.equal(harness.element(credentialFormIds(provider).error).textContent, "Bitte das App-Passwort eingeben.");
    assert.equal(harness.element(`cred-${provider}_base_url`).value, "https://proxy.example.test");
  }
});

test("a protected save sends the password once and clears it from the DOM", async () => {
  const harness = loadProviderConnections();
  const password = "synthetic-app-password";
  harness.setData({ credentials: { fields: statusFields } });
  harness.element("cred-wahoo_client_id").value = "new-client";
  harness.element(credentialPasswordIds("wahoo").input).value = password;
  harness.setApi(async () => ({ fields: statusFields }));

  await harness.fn("saveProviderCredentials")(event(), "wahoo");

  assert.deepEqual(JSON.parse(harness.calls[0].body), { wahoo_client_id: "new-client", app_password: password });
  for (const el of harness.elements.values()) {
    assert.ok(!String(el.value).includes(password), `value of ${el.id} holds the password`);
    assert.ok(!String(el.textContent).includes(password), `text of ${el.id} holds the password`);
  }
  assert.equal(harness.element(credentialPasswordIds("wahoo").row).hidden, true);
});

test("a rejected password shows the server message and clears every entry", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { fields: statusFields } });
  harness.element("cred-openai_base_url").value = "https://proxy.example.test/v1";
  harness.element(credentialPasswordIds("openai").input).value = "wrong";
  harness.setApi(async () => { throw new Error("Das App-Passwort fehlt oder ist falsch. Es wurde nichts geändert."); });

  await harness.fn("saveProviderCredentials")(event(), "openai");

  assert.match(harness.element(credentialFormIds("openai").error).textContent, /App-Passwort/);
  assert.equal(harness.element(credentialPasswordIds("openai").input).value, "");
  assert.equal(harness.element("cred-openai_base_url").value, "");
});

test("unprotected saves never send a password", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { fields: statusFields } });
  harness.element("cred-openai_api_key").value = "sk-plain";
  harness.element(credentialPasswordIds("openai").input).value = "stray";
  harness.setApi(async () => ({ fields: statusFields }));

  await harness.fn("saveProviderCredentials")(event(), "openai");

  assert.deepEqual(JSON.parse(harness.calls[0].body), { openai_api_key: "sk-plain" });
});

test("a save with only blank inputs is rejected without a request", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { fields: statusFields } });
  harness.element("cred-wahoo_client_id").value = "  ";
  harness.element("cred-wahoo_client_secret").value = "";

  await harness.fn("saveProviderCredentials")(event(), "wahoo");

  assert.equal(harness.calls.length, 0);
  const error = harness.element(credentialFormIds("wahoo").error);
  assert.equal(error.textContent, "Bitte mindestens einen Wert eingeben.");
  assert.equal(error.hidden, false);
});

test("the submit button and its clear buttons are disabled while a save is in flight", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { fields: statusFields } });
  harness.element("cred-intervals_api_key").value = "key-123456";
  let finish;
  harness.setApi(() => new Promise((resolve) => { finish = resolve; }));

  const pending = harness.fn("saveProviderCredentials")(event(), "intervals");
  const submit = harness.element(credentialFormIds("intervals").submit);
  assert.equal(submit.disabled, true);
  assert.equal(submit.textContent, "Wird gespeichert…");

  finish({ fields: statusFields });
  await pending;
  assert.equal(submit.disabled, false);
  assert.equal(submit.textContent, "Speichern");
});

test("a failed save shows the server message and still clears the inputs", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { fields: statusFields } });
  harness.element("cred-intervals_athlete_id").value = "not valid";
  harness.setApi(async () => { throw new Error("Athlete-ID ist ungültig."); });

  await harness.fn("saveProviderCredentials")(event(), "intervals");

  assert.equal(harness.element("cred-intervals_athlete_id").value, "");
  const error = harness.element(credentialFormIds("intervals").error);
  assert.equal(error.textContent, "Athlete-ID ist ungültig.");
  assert.equal(error.hidden, false);
});

test("clearing a stored value asks first and then sends null", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { fields: statusFields } });
  harness.setApi(async () => ({ fields: statusFields }));

  harness.context.confirmAnswer = false;
  await harness.fn("clearProviderCredential")("openai_api_key", "openai");
  assert.equal(harness.calls.length, 0);

  harness.context.confirmAnswer = true;
  await harness.fn("clearProviderCredential")("openai_api_key", "openai");
  assert.equal(harness.confirmations.length, 2);
  assert.match(harness.confirmations[0].title, /OpenAI-API-Schlüssel/);
  assert.equal(harness.calls.length, 1);
  assert.equal(harness.calls[0].method, "PUT");
  assert.deepEqual(JSON.parse(harness.calls[0].body), { openai_api_key: null });
});

test("Garmin login stores nothing in the page and moves to the MFA step", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { garmin_connection: { connected: false, source: "none", mfa_pending: false } } });
  harness.setApi(async (requestPath) => {
    if (requestPath === "/api/garmin/login") {
      harness.setLoadedData({ credentials: { garmin_connection: { connected: false, source: "none", mfa_pending: true } } });
      return { status: "mfa_required", garmin_connection: { connected: false, mfa_pending: true } };
    }
    return {};
  });
  harness.element("garmin-email").value = " athlete@example.test ";
  harness.element("garmin-password").value = "garmin-pass-value";

  await harness.fn("submitGarminLogin")(event());

  assert.deepEqual(JSON.parse(harness.calls[0].body), { email: "athlete@example.test", password: "garmin-pass-value" });
  assert.equal(harness.element("garmin-email").value, "");
  assert.equal(harness.element("garmin-password").value, "");
  assert.equal(harness.element("garmin-login-form").hidden, true);
  assert.equal(harness.element("garmin-mfa-form").hidden, false);
  assert.equal(harness.element("garmin-connection-status").textContent, "Bestätigungscode von Garmin erforderlich");
  for (const el of harness.elements.values()) {
    assert.ok(!String(el.value).includes("garmin-pass-value"), `value of ${el.id} holds the password`);
  }
});

test("the MFA code completes the login and clears the code input", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { garmin_connection: { connected: false, source: "none", mfa_pending: true } } });
  harness.setApi(async (requestPath) => {
    if (requestPath === "/api/garmin/login/mfa") {
      harness.setLoadedData({ credentials: { garmin_connection: { connected: true, source: "db", connected_at: "2026-10-18T06:00:00Z" } } });
      return { status: "connected", garmin_connection: { connected: true, source: "db" } };
    }
    return {};
  });
  harness.element("garmin-mfa-code").value = "123456";

  await harness.fn("submitGarminMfa")(event());

  assert.equal(harness.calls[0].path, "/api/garmin/login/mfa");
  assert.equal(harness.calls[0].method, "POST");
  assert.deepEqual(JSON.parse(harness.calls[0].body), { code: "123456" });
  assert.equal(harness.element("garmin-mfa-code").value, "");
  assert.equal(harness.element("garmin-connected").hidden, false);
  assert.equal(harness.element("garmin-mfa-form").hidden, true);
  assert.equal(harness.element("garmin-connection-status").textContent, "Verbunden");
  assert.equal(harness.element("garmin-source").textContent, "In der App gespeichert");
});

test("an empty MFA code is rejected without a request", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { garmin_connection: { connected: false, mfa_pending: true } } });
  harness.element("garmin-mfa-code").value = "   ";

  await harness.fn("submitGarminMfa")(event());

  assert.equal(harness.calls.length, 0);
  assert.equal(harness.element("garmin-mfa-error").hidden, false);
});

test("a discarded pending login returns from the MFA step to the login form", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { garmin_connection: { connected: false, mfa_pending: true } } });
  harness.setApi(async () => {
    const error = new Error("Zu viele falsche Codes.");
    error.status = 409;
    throw error;
  });
  harness.element("garmin-mfa-code").value = "000000";

  await harness.fn("submitGarminMfa")(event());

  assert.equal(harness.element("garmin-mfa-form").hidden, true);
  assert.equal(harness.element("garmin-login-form").hidden, false);
  assert.equal(harness.element("garmin-login-error").textContent, "Zu viele falsche Codes.");
});

test("cancelling the MFA step returns to the login form", () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { garmin_connection: { connected: false, mfa_pending: true } } });
  assert.equal(harness.element("garmin-mfa-form").hidden, false);

  harness.fn("cancelGarminMfa")();

  assert.equal(harness.element("garmin-mfa-form").hidden, true);
  assert.equal(harness.element("garmin-login-form").hidden, false);
  assert.equal(harness.calls.length, 0);
});

test("disconnecting Garmin asks first and posts an empty body", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { garmin_connection: { connected: true, source: "db" } } });
  harness.setApi(async () => ({ garmin_connection: { connected: false, source: "none" } }));

  harness.context.confirmAnswer = false;
  await harness.fn("disconnectGarmin")();
  assert.equal(harness.calls.length, 0);

  harness.context.confirmAnswer = true;
  await harness.fn("disconnectGarmin")();
  assert.equal(harness.calls.length, 1);
  assert.equal(harness.calls[0].path, "/api/garmin/disconnect");
  assert.equal(harness.calls[0].method, "POST");
  assert.equal(harness.calls[0].body, "{}");
});

test("the save payload drops blank and non-string values", () => {
  const payload = credentialSavePayload(
    { openai_api_key: "  sk-1  ", openai_base_url: "   ", intervals_api_key: null },
    CREDENTIAL_FORMS.openai.concat(CREDENTIAL_FORMS.intervals),
  );
  assert.deepEqual(payload, { openai_api_key: "sk-1" });
});

test("source views fall back to none for unknown sources", () => {
  assert.deepEqual(credentialSourceView({ source: "db" }), { source: "db", label: "In der App gespeichert", removable: true });
  assert.deepEqual(credentialSourceView({ source: "env" }), { source: "env", label: "Server-Einstellung", removable: false });
  assert.deepEqual(credentialSourceView({ source: "weird" }), { source: "none", label: "Nicht eingerichtet", removable: false });
  assert.deepEqual(credentialSourceView(undefined), { source: "none", label: "Nicht eingerichtet", removable: false });
});

test("the Garmin card mode follows garmin_connection and the legacy flag", () => {
  assert.equal(garminCardView({ connected: true, source: "file" }).sourceLabel, "Aus Token-Datei");
  assert.equal(garminCardView(undefined, true).mode, "connected");
  assert.equal(garminCardView({ connected: false, mfa_pending: true }).mode, "mfa");
  assert.equal(garminCardView({ connected: false }, false, { mfaHint: true }).mode, "mfa");
  assert.equal(garminCardView({ connected: false, mfa_pending: true }, false, { loginRestarted: true }).mode, "login");
  assert.equal(garminCardView({ connected: false }).status, "Nicht verbunden");
});

test("the Yazio form saves only filled fields and clears every input", async () => {
  const harness = loadProviderConnections();
  harness.setData({ credentials: { fields: { ...statusFields, yazio_email: { source: "db", configured: true } } } });
  assert.equal(harness.element(credentialFieldIds("yazio_email").source).textContent, "In der App gespeichert");
  assert.equal(harness.element(credentialFieldIds("yazio_email").current).textContent, "");
  harness.element("cred-yazio_email").value = " athlete@example.test ";
  harness.element("cred-yazio_password").value = "synthetic-password";
  harness.setApi(async () => ({ fields: statusFields }));

  await harness.fn("saveProviderCredentials")(event(), "yazio");

  assert.deepEqual(JSON.parse(harness.calls[0].body), { yazio_email: "athlete@example.test", yazio_password: "synthetic-password" });
  for (const field of ["yazio_email", "yazio_password"]) {
    assert.equal(harness.element(`cred-${field}`).value, "");
  }
});


test("Yazio status is passive and explicit check renders a safe result", async () => {
  const harness = loadProviderConnections();
  harness.setApi(async (url) => url.endsWith("/status") ? { status: "unchecked" } : { status: "success", checked_at: "2026-01-01T00:00:00Z" });
  await harness.fn("loadYazioStatus")();
  assert.equal(harness.element("yazioConnectionStatus").textContent, "Nicht geprüft");
  assert.equal(harness.element("yazioConnectionDetail").textContent, "Noch nicht geprüft");
  assert.equal(harness.calls[0].method, "GET");
  await harness.fn("checkYazioConnection")();
  assert.equal(harness.calls[1].method, "POST");
  assert.equal(harness.element("yazioConnectionStatus").textContent, "Verbunden");
  assert.match(harness.element("yazioConnectionDetail").textContent, /Anmeldung erfolgreich · Geprüft:/);
  harness.setApi(async () => { throw Error("synthetic secret"); });
  await harness.fn("checkYazioConnection")();
  assert.equal(harness.element("yazioConnectionStatus").textContent, "Nicht geprüft");
  assert.equal(harness.element("yazioConnectionDetail").textContent, "Status nicht verfügbar");
});

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

test("Yazio ignores out-of-order status GET and overlapping checks", async () => {
  const harness = loadProviderConnections();
  const requests = [];
  harness.setApi(() => { const request = deferred(); requests.push(request); return request.promise; });
  const oldGet = harness.fn("loadYazioStatus")();
  const newerGet = harness.fn("loadYazioStatus")();
  requests[1].resolve({ status: "unchecked" });
  await newerGet;
  requests[0].resolve({ status: "success" });
  await oldGet;
  assert.equal(harness.element("yazioConnectionDetail").textContent, "Noch nicht geprüft");

  const first = harness.fn("checkYazioConnection")();
  const second = harness.fn("checkYazioConnection")();
  requests[2].resolve({ status: "success" });
  await first;
  assert.equal(harness.element("yazioCheckButton").disabled, true);
  requests[3].resolve({ status: "auth_failed" });
  await second;
  assert.equal(harness.element("yazioConnectionStatus").textContent, "Fehler");
  assert.match(harness.element("yazioConnectionDetail").textContent, /abgelehnt/);
  assert.equal(harness.element("yazioCheckButton").disabled, false);
});

test("a pending passive status cannot overwrite a newer explicit check", async () => {
  const harness = loadProviderConnections();
  const oldStatus = deferred();
  harness.setApi((url) => url.endsWith("/status") ? oldStatus.promise : Promise.resolve({ status: "success" }));
  const pending = harness.fn("loadYazioStatus")();
  await harness.fn("checkYazioConnection")();
  oldStatus.resolve({ status: "unchecked" });
  await pending;
  assert.equal(harness.element("yazioConnectionStatus").textContent, "Verbunden");
});

test("credential changes invalidate pending GET and POST status results", async () => {
  for (const operation of ["loadYazioStatus", "checkYazioConnection"]) {
    const harness = loadProviderConnections();
    const pendingStatus = deferred();
    const save = deferred();
    harness.setApi((url, options) => {
      if (options.method === "PUT") return save.promise;
      if (url.endsWith("/status") && harness.calls.length > 2) return Promise.resolve({ status: "unchecked" });
      return pendingStatus.promise;
    });
    const pending = harness.fn(operation)();
    harness.element("cred-yazio_password").value = "new-synthetic-password";
    const saving = harness.fn("saveProviderCredentials")(event(), "yazio");
    pendingStatus.resolve({ status: "success" });
    await pending;
    assert.notEqual(harness.element("yazioConnectionStatus").textContent, "Verbunden");
    save.resolve({});
    await saving;
    assert.equal(harness.element("yazioConnectionDetail").textContent, "Noch nicht geprüft");
  }
});

test("a Schreibend credential shows its marked chip and its client", () => {
  const harness = loadProviderConnections();
  const { context, fn } = harness;
  context.h = (tag, props, ...children) => ({ tag, props, children: children.flat() });
  context.messageActionButton = (icon, label) => ({ icon, label, addEventListener() {} });
  context.formatTime = (value) => `T(${value})`;
  const row = fn("mcpCredentialRow")({
    id: "a1b2c3d4", label: "Desktop", scope: "full", created_at: "2026-12-01T07:00:00+00:00",
    client_address: "192.168.1.30",
  });
  const [head, meta] = row.children[0].children;
  const chip = head.children[1];
  assert.equal(chip.props, "credential-source is-full");
  assert.deepEqual(chip.children, ["Schreibend"]);
  assert.deepEqual(meta.children, ["Erstellt T(2026-12-01T07:00:00+00:00) · noch nicht benutzt · 192.168.1.30"]);
  // A key of the former middle level reads only and says so (#4519).
  const narrowed = fn("mcpCredentialRow")({ id: "b2c3d4e5", label: "Handy", scope: "read", narrowed: true, created_at: "2026-11-30T07:00:00+00:00" });
  const narrowedChip = narrowed.children[0].children[0].children[1];
  assert.equal(narrowedChip.props, "credential-source");
  assert.deepEqual(narrowedChip.children, ["Lesend (früher Schreiben)"]);
});

test("the MCP card lists recent operations with the Coach receipt line and names", () => {
  const harness = loadProviderConnections();
  const { context, element, fn } = harness;
  context.h = (tag, props, ...children) => ({ tag, props, children: children.flat() });
  context.messageActionButton = (icon, label) => ({ icon, label, addEventListener() {} });
  context.formatTime = (value) => `T(${value})`;
  const lines = [];
  context.changesLine = (message, changes, labels, onUndone) => {
    lines.push({ id: message.client_turn_id, changes, labels, onUndone });
    return { line: message.client_turn_id };
  };
  let rows = null;
  element("mcpTurnList").replaceChildren = (...children) => { rows = children; };
  fn("renderMcpCredentials")({
    enabled: true,
    credentials: [{ id: "a1b2c3d4", label: "Handy", scope: "full", created_at: "2026-11-30T07:00:00+00:00" }],
    turns: [
      { client_turn_id: "mcp:1", changed_at: "2026-11-30T07:42:00+00:00", labels: ["Ernährungseintrag gespeichert"], undoable: true, undone_at: null, credentials: ["a1b2c3d4", "00000000", "11111111"], credential_labels: { "11111111": "Laptop" } },
      { client_turn_id: "mcp:2", changed_at: "2026-11-29T19:10:00+00:00", labels: ["Feedback gespeichert"], undoable: false, undone_at: "2026-11-29T20:00:00+00:00", credentials: [] },
    ],
  });
  assert.equal(element("mcpTurns").hidden, false);
  assert.equal(rows.length, 2);
  assert.deepEqual(rows[0].children[0].children, ["T(2026-11-30T07:42:00+00:00) · Handy, widerrufener Zugang, Laptop"]);
  assert.deepEqual(lines.map((line) => [line.id, line.changes.undoable, Boolean(line.changes.undone_at)]), [["mcp:1", true, false], ["mcp:2", false, true]]);
  assert.equal(typeof lines[0].onUndone, "function");
  // Older undoable turns beyond those listed are counted only (#4432).
  fn("renderMcpCredentials")({ enabled: true, credentials: [], turns: [], unlisted: 3 });
  assert.deepEqual(rows.at(-1).children[0].children, ["3 ältere rücknehmbar"]);
  fn("renderMcpCredentials")({ enabled: true, credentials: [], turns: [] });
  assert.equal(element("mcpTurns").hidden, true);
});

test("a turn names its time and access, and the card warns without a push device", () => {
  const harness = loadProviderConnections();
  const { context, element, fn } = harness;
  context.h = (tag, props, ...children) => ({ tag, props, children: children.flat() });
  context.messageActionButton = (icon, label) => ({ icon, label, addEventListener() {} });
  context.formatTime = (value) => `T(${value})`;
  context.changesLine = () => ({});
  let rows = null;
  element("mcpTurnList").replaceChildren = (...children) => { rows = children; };
  const full = { id: "a1b2c3d4", label: "Desktop", scope: "full", created_at: "2026-12-01T07:00:00+00:00" };
  const turn = { client_turn_id: "mcp:1", changed_at: "2026-12-01T07:42:00+00:00", labels: ["Trainingsplan ersetzt"], undoable: true, credentials: ["a1b2c3d4"], full_access: true };
  fn("renderMcpCredentials")({ enabled: true, push_subscribed: false, credentials: [full], turns: [turn] });
  // One writing level (#4519): no level word on the turn.
  assert.deepEqual(rows[0].children[0].children, ["T(2026-12-01T07:42:00+00:00) · Desktop"]);
  assert.equal(element("mcpPushWarning").hidden, false);
  fn("renderMcpCredentials")({ enabled: true, push_subscribed: true, credentials: [full], turns: [] });
  assert.equal(element("mcpPushWarning").hidden, true);
  fn("renderMcpCredentials")({ enabled: true, push_subscribed: false, credentials: [{ ...full, scope: "read", narrowed: true }], turns: [] });
  assert.equal(element("mcpPushWarning").hidden, true);
});

test("the Garmin card shows its own workouts by state, counts only (#4456)", () => {
  const base = { planned: 12, horizon_days: 14, surplus: 37, intervals_copies: 0, done: 0, total: 0 };
  const idle = garminOwnWorkoutsView({ ...base, status: "idle" });
  assert.equal(idle.planned, "12 geplant · 14 Tage");
  assert.equal(idle.check, true);
  assert.equal(idle.preview, false);
  assert.equal(garminOwnWorkoutsView({ ...base, status: "checking" }).line, "Prüfe …");
  const counts = { vergangen: 21, doppelt: 9, ohne_einheit: 7 };
  const preview = garminOwnWorkoutsView({ ...base, status: "preview", check_id: "c1", counts });
  assert.equal(preview.surplus, "37 eigene Workouts überzählig");
  assert.deepEqual(preview.counts, ["21 vergangen", "9 doppelt", "7 ohne Einheit"]);
  assert.equal(preview.remove, "37 entfernen");
  assert.equal(preview.check, false);
  // "Abbrechen" hides that check's preview; a new check shows its own.
  assert.equal(garminOwnWorkoutsView({ ...base, status: "preview", check_id: "c1", counts }, "c1").check, true);
  const running = garminOwnWorkoutsView({ ...base, status: "running", done: 20, total: 37 });
  assert.equal(running.line, "Läuft noch · 20 von 37");
  assert.equal(running.check, false);
  assert.equal(running.stop, true);
  assert.equal(idle.stop, false);
  const clean = garminOwnWorkoutsView({ ...base, status: "clean", surplus: 0, intervals_copies: 4 });
  assert.equal(clean.line, "Sauber · 12 geplant");
  const partial = garminOwnWorkoutsView({ ...base, status: "partial", surplus: 0 });
  assert.equal(partial.line, "Nicht alles gelesen · erneut prüfen");
  assert.equal(partial.check, true);
  assert.ok(clean.intervals.startsWith("4 sehen nach Intervals.icu-Uploads aus"));
});

// The receipt line of an MCP operation and its whole-operation undo.
function undoHarness({ confirmed = true, apiResult = {}, apiError } = {}) {
  const calls = { api: [], confirm: [], toasts: [], loads: [] };
  const context = extractFunctions("provider-connections.js", ["changesLine", "undoMcpTurn"], {
    document: fakeDocument(),
    async requestConfirmation(message, options) { calls.confirm.push({ message, options }); return confirmed; },
    async api(url, options) {
      calls.api.push({ url, body: JSON.parse(options.body), method: options.method });
      if (apiError) throw apiError;
      return apiResult;
    },
    toast(message, isError) { calls.toasts.push({ message, isError: Boolean(isError) }); },
    async load(url, areas) { calls.loads.push({ url, areas: [...areas] }); },
  });
  return { context, calls };
}

const turnLabels = ["Profil aktualisiert", "Trainingsvorlagen bearbeitet (2)"];

test("an undoable MCP operation lists its changes with one undo button", () => {
  const { context } = undoHarness();
  const line = context.changesLine({ client_turn_id: "mcp:1" }, { undoable: true, undone_at: null }, turnLabels);
  assert.equal(line.className, "message-changes");
  assert.equal(line.children[0].className, "message-changes-icon");
  assert.equal(line.children[1].textContent, "Profil aktualisiert · Trainingsvorlagen bearbeitet (2)");
  assert.equal(line.children[2].className, "message-undo");
  assert.equal(line.children[2].type, "button");
  assert.equal(line.children[2].textContent, "Rückgängig");
});

test("undone, untracked and turn-less operations show no undo button", () => {
  const { context } = undoHarness();
  const cases = [
    [{ client_turn_id: "mcp:1" }, { undoable: true, undone_at: "2026-10-14T10:00:00Z" }, "Zurückgenommen: "],
    [{ client_turn_id: "mcp:1" }, { undoable: false, undone_at: null }, "Profil aktualisiert"],
    [{}, { undoable: true, undone_at: null }, "Profil aktualisiert"],
  ];
  for (const [turn, changes, prefix] of cases) {
    const line = context.changesLine(turn, changes, turnLabels);
    assert.equal(line.children.length, 2);
    assert.ok(line.children[1].textContent.startsWith(prefix));
  }
});

test("a cancelled confirmation sends nothing and re-enables the button", async () => {
  const { context, calls } = undoHarness({ confirmed: false });
  const button = new FakeElement("button");
  await context.undoMcpTurn("mcp:1", button);
  assert.equal(calls.confirm.length, 1);
  assert.match(calls.confirm[0].message, /Intervals\.icu bleibt unverändert/);
  assert.deepEqual(calls.api, []);
  assert.equal(button.disabled, false);
});

test("a confirmed undo reloads the local areas and refreshes the list", async () => {
  const { context, calls } = undoHarness({ apiResult: { status: "undone" } });
  let refreshed = 0;
  await context.undoMcpTurn("mcp:1", new FakeElement("button"), () => { refreshed += 1; });
  assert.deepEqual(calls.api, [{ url: "/api/change-history/undo-turn", method: "POST", body: { client_turn_id: "mcp:1" } }]);
  assert.deepEqual(calls.toasts, [{ message: "Änderungen zurückgenommen", isError: false }]);
  assert.deepEqual(calls.loads, [{ url: "/api/bootstrap?local=1", areas: ["plan", "library", "profile"] }]);
  assert.equal(refreshed, 1);
});

test("an undo of removals a sync already carried says they come back unsynced (#4438)", async () => {
  const note = "1 Eintrag war schon bei Intervals.icu oder Garmin gelöscht; er ist wieder lokal und noch nicht synchronisiert, die nächste Synchronisierung legt ihn dort neu an.";
  const { context, calls } = undoHarness({ apiResult: { status: "undone", sync_note: note } });
  await context.undoMcpTurn("mcp:1", new FakeElement("button"));
  assert.deepEqual(calls.toasts, [{ message: note, isError: false }]);
});

test("a refused undo shows the reason, refreshes the list and lets the athlete retry", async () => {
  const { context, calls } = undoHarness({ apiError: new Error("Diese Änderungen wurden bereits zurückgenommen.") });
  const button = new FakeElement("button");
  let refreshed = 0;
  await context.undoMcpTurn("mcp:1", button, () => { refreshed += 1; });
  assert.deepEqual(calls.loads, []);
  assert.deepEqual(calls.toasts, [{ message: "Diese Änderungen wurden bereits zurückgenommen.", isError: true }]);
  assert.equal(refreshed, 1);
  assert.equal(button.disabled, false);
});

test("a second click while the undo runs is ignored", async () => {
  const { context, calls } = undoHarness();
  const button = new FakeElement("button");
  button.disabled = true;
  await context.undoMcpTurn("mcp:1", button);
  assert.deepEqual(calls.confirm, []);
  assert.deepEqual(calls.api, []);
});
