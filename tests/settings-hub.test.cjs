const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions } = require("./frontend-harness.cjs");
const {
  CONNECTION_CHIPS,
  connectionKind,
  intervalsConnectionKind,
  yazioConnectionKind,
  garminConnectionKind,
  garminSourceLines,
} = require("../public/connection-status.js");

test("chips are words: connected, not set up, error or not checked", () => {
  assert.deepEqual(Object.values(CONNECTION_CHIPS), ["Verbunden", "Nicht eingerichtet", "Fehler", "Nicht geprüft"]);
  assert.equal(connectionKind({ configured: false, error: true }), "off");
  assert.equal(connectionKind({ configured: true, error: true }), "error");
  assert.equal(connectionKind({ configured: true }), "ok");
  assert.equal(connectionKind({ configured: true, unchecked: true }), "unchecked");
});

test("Intervals.icu and Yazio map their states to chips", () => {
  assert.equal(intervalsConnectionKind({ configured: false, state: "not_configured" }), "off");
  assert.equal(intervalsConnectionKind({ configured: true, state: "configured" }), "unchecked");
  assert.equal(intervalsConnectionKind({ configured: true, state: "error" }), "error");
  assert.equal(intervalsConnectionKind({ configured: true, state: "syncing" }), "ok");
  assert.equal(yazioConnectionKind("success"), "ok");
  assert.equal(yazioConnectionKind("not_configured"), "off");
  assert.equal(yazioConnectionKind("auth_failed"), "error");
  assert.equal(yazioConnectionKind("unchecked"), "unchecked");
  assert.equal(yazioConnectionKind(undefined), "unchecked");
});

test("Garmin is an error for a rejected or expired key, an expiring key stays connected", () => {
  assert.equal(garminConnectionKind({ configured: false }), "off");
  assert.equal(garminConnectionKind({ configured: true, available: false }), "off");
  assert.equal(garminConnectionKind({ configured: true }), "ok");
  assert.equal(garminConnectionKind({ configured: true, last_error: "x" }), "error");
  assert.equal(garminConnectionKind({ configured: true, personal_api: { configured: true, state: "rejected" } }), "error");
  assert.equal(garminConnectionKind({ configured: true, personal_api: { configured: true, state: "expired" } }), "error");
  assert.equal(garminConnectionKind({ configured: true, personal_api: { configured: true, state: "expiring" } }), "ok");
});

test("Garmin names the Personal API key and the SDK login in words", () => {
  assert.deepEqual(garminSourceLines({ configured: true }, false), [], "an unset card names nothing beside its chip");
  assert.deepEqual(garminSourceLines({ configured: true }, true), [
    { label: "API-Schlüssel", text: "nicht eingerichtet" },
    { label: "Garmin-Anmeldung", text: "aktiv" },
  ]);
  assert.deepEqual(garminSourceLines({ personal_api: { configured: true, state: "expired" }, sdk_skipped: { reason: "login_failed" } }, true), [
    { label: "API-Schlüssel", text: "abgelaufen" },
    { label: "Garmin-Anmeldung", text: "erneuern" },
  ]);
  assert.deepEqual(garminSourceLines({ personal_api: { configured: true, state: "valid", expires_on: "2027-02-12" } }, false), [
    { label: "API-Schlüssel", text: "gültig bis 2027-02-12" },
    { label: "Garmin-Anmeldung", text: "nicht eingerichtet" },
  ]);
});

function profileSummaries(profile) {
  const context = extractFunctions("views.js", ["PROFILE_SPORT_LABELS", "profileSportsLabel", "PROFILE_TRAINING_MODEL_LABELS", "PROFILE_SUMMARY_EMPTY", "PROFILE_SUMMARY_GOALS_LENGTH", "profileGoalsLine", "profilePreferencesLine", "profileSleepTarget", "profileSummaries"]);
  return JSON.parse(JSON.stringify(context.profileSummaries(profile)));
}

test("each profile section summarises itself in one line", () => {
  const summaries = profileSummaries({
    name: "Ada",
    sports: "Cycling,Running",
    typical_weekly_volume: "8 h",
    goals: "Ironman 70.3 im September\nDanach Pause",
    training_model: "polarized",
    training_preferences: "Draußen",
    training_preferences_running: "Trail",
    timezone: "Europe/Berlin",
    weather_location: "Münster",
    sleep_target_hours: "8",
    coaching_style: "Direkt",
  });
  assert.deepEqual(summaries, {
    profileSummary: "Ada · Radfahren, Laufen · Europe/Berlin · Münster · Schlafziel 8 h · Direkt",
    profileGoalsSummary: "8 h · Ironman 70.3 im September",
    profileTrainingSummary: "Polarisiert · 2 Präferenzen",
  });
  assert.equal("profileSourcesSummary" in summaries, false);
});

test("the sleep target reads in the app's duration style, not as decimal hours", () => {
  const summary = (hours) => profileSummaries({ name: "Ada", sleep_target_hours: hours }).profileSummary;
  assert.equal(summary("7.5"), "Ada · Schlafziel 7 h 30 min");
  assert.equal(summary(8), "Ada · Schlafziel 8 h");
  assert.equal(summary("6.25"), "Ada · Schlafziel 6 h 15 min");
  // No or an unusable target names none.
  for (const none of ["", null, undefined, 0, "x"]) assert.equal(summary(none), "Ada");
});

test("an empty profile says so in every section", () => {
  const summaries = profileSummaries({});
  assert.deepEqual(Object.values(summaries), ["Noch nicht ausgefüllt", "Noch nicht ausgefüllt", "Noch nicht ausgefüllt"]);
});

test("long goals are cut for the one-line summary", () => {
  const summaries = profileSummaries({ goals: "x".repeat(80) });
  assert.equal(summaries.profileGoalsSummary.length, 40);
  assert.ok(summaries.profileGoalsSummary.endsWith("…"));
});

test("the Intervals.icu detail names the last export, also one that was no library push", () => {
  const { intervalsConnectionDetail } = extractFunctions("views.js", ["intervalsConnectionDetail"], { formatTime: (value) => `um ${value}` });
  const base = { configured: true, library_sync: { last_sync_at: null, state: {} } };
  assert.equal(intervalsConnectionDetail({ ...base, state: "connected", last_used_at: "T1" }), "Letzte Aktualisierung: um T1");
  assert.equal(intervalsConnectionDetail({ ...base, state: "configured" }), "Nicht geprüft");
  assert.equal(intervalsConnectionDetail({ ...base, state: "error", last_error: null }), "Letzter Export fehlgeschlagen");
});

test("the Coach model list groups OpenAI and Claude and names the resolved Claude model", () => {
  const { modelOptionLabel, modelNoticeText } = extractFunctions("views.js", ["modelOptionLabel", "modelNoticeText"]);
  assert.equal(modelOptionLabel({ id: "gpt-6-luna", label: "GPT-6 Luna", provider: "openai" }), "GPT-6 Luna");
  assert.equal(modelOptionLabel({ id: "claude-opus", label: "Opus", provider: "anthropic", model: "claude-opus-5-5" }), "Opus (claude-opus-5-5)");
  assert.equal(modelOptionLabel({ id: "claude-haiku", label: "Haiku", provider: "anthropic", model: null }), "Haiku");
  assert.equal(modelOptionLabel({ id: "claude-haiku", label: "Haiku", provider: "anthropic", model: "claude-haiku-5-5", disabled: true }), "Haiku – Anthropic-Schlüssel fehlt");
  const options = [
    { id: "claude-opus", label: "Opus", provider: "anthropic", model: "claude-opus-5-5", rejected: "claude-opus-5-6" },
    { id: "claude-sonnet", label: "Sonnet", provider: "anthropic", model: "claude-sonnet-5-5", rejected: null },
  ];
  assert.equal(modelNoticeText({ selected: "claude-opus", options }), "claude-opus-5-6 abgelehnt – Coach nutzt claude-opus-5-5.");
  assert.equal(modelNoticeText({ selected: "claude-sonnet", options }), "");
  assert.equal(modelNoticeText(undefined), "");
});

test("the chat needs the selected model's key; before a load it stays usable", () => {
  const { coachConfigured } = extractFunctions("coach.js", ["coachConfigured"]);
  assert.equal(coachConfigured(undefined), true);
  assert.equal(coachConfigured({ openai: true, coach: false }), false);
  assert.equal(coachConfigured({ openai: false, coach: true }), true);
  // An older server without the coach flag keeps the OpenAI rule.
  assert.equal(coachConfigured({ openai: false }), false);
});

test("a quick action needs the planning model's key, the morning check-in the chat's (#2639)", () => {
  const state = { data: { model: { tasks: { planning: { ready: false } } } } };
  const { coachConfigured } = extractFunctions("coach.js", ["coachConfigured"], { state });
  const chatReady = { coach: true };
  assert.equal(coachConfigured(chatReady, "plan_week"), false);
  assert.equal(coachConfigured(chatReady, "morning_checkin"), true);
  assert.equal(coachConfigured(chatReady), true);
  state.data.model.tasks.planning.ready = true;
  assert.equal(coachConfigured({ coach: false }, "session_analysis"), true);
  assert.equal(coachConfigured({ coach: false }), false);
});

test("a control of a task without a key is off with its reason, and loses it when the key is there", () => {
  const { setKeyOff, keyOffTitle } = extractFunctions("views.js", ["MODEL_PROVIDER_GROUPS", "KEY_OFF_PREFIX", "keyOffTitle", "setKeyOff"]);
  const model = { selected: "gpt-6-luna", tasks: { planning: { model: "claude-opus" } }, options: [{ id: "gpt-6-luna", provider: "openai" }, { id: "claude-opus", provider: "anthropic" }] };
  assert.equal(keyOffTitle(model, "planning"), "Der Schlüssel für Claude fehlt (Mehr › Anbindungen).");
  assert.equal(keyOffTitle(model, "nutrition"), "Der Schlüssel für OpenAI fehlt (Mehr › Anbindungen).");
  const button = { disabled: false, title: "", removeAttribute(name) { this[name] = ""; } };
  setKeyOff(button, true, keyOffTitle(model, "planning"));
  assert.equal(button.disabled, true);
  assert.equal(button.title, "Der Schlüssel für Claude fehlt (Mehr › Anbindungen).");
  setKeyOff(button, false);
  assert.equal(button.disabled, false);
  assert.equal(button.title, "");
  button.title = "own title";
  setKeyOff(button, false);
  assert.equal(button.title, "own title");
});
