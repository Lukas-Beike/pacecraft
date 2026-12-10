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
  assert.deepEqual(garminSourceLines({ personal_api: { configured: true, state: "expired" } }, true), [
    { label: "API-Schlüssel", text: "abgelaufen" },
    { label: "Garmin-Anmeldung", text: "aktiv" },
  ]);
  assert.deepEqual(garminSourceLines({ personal_api: { configured: true, state: "valid", expires_on: "2027-02-12" } }, false), [
    { label: "API-Schlüssel", text: "gültig bis 2027-02-12" },
    { label: "Garmin-Anmeldung", text: "nicht eingerichtet" },
  ]);
});

function profileSummaries(profile) {
  const context = extractFunctions("views.js", ["PROFILE_SUMMARY_EMPTY", "PROFILE_SUMMARY_GOALS_LENGTH", "profileGoalsLine", "profileSleepTarget", "profileSummaries"]);
  return JSON.parse(JSON.stringify(context.profileSummaries(profile)));
}

test("each profile section summarises itself in one line", () => {
  const summaries = profileSummaries({
    name: "Ada",
    goals: "Gewicht halten\nDanach Pause",
    timezone: "Europe/Berlin",
    sleep_target_hours: "8",
    coaching_style: "Direkt",
  });
  assert.deepEqual(summaries, {
    profileSummary: "Ada · Europe/Berlin · Schlafziel 8 h · Direkt",
    profileGoalsSummary: "Gewicht halten",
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
  assert.deepEqual(Object.values(summaries), ["Noch nicht ausgefüllt", "Noch nicht ausgefüllt"]);
});

test("long goals are cut for the one-line summary", () => {
  const summaries = profileSummaries({ goals: "x".repeat(80) });
  assert.equal(summaries.profileGoalsSummary.length, 40);
  assert.ok(summaries.profileGoalsSummary.endsWith("…"));
});

test("the Intervals.icu detail names the last read", () => {
  const { intervalsConnectionDetail } = extractFunctions("views.js", ["intervalsConnectionDetail"], { formatTime: (value) => `um ${value}` });
  const base = { configured: true };
  assert.equal(intervalsConnectionDetail({ ...base, state: "connected", last_used_at: "T1" }), "Letzte Aktualisierung: um T1");
  assert.equal(intervalsConnectionDetail({ ...base, state: "connected" }), "Noch kein Abruf durchgeführt");
  assert.equal(intervalsConnectionDetail({ ...base, state: "configured" }), "Nicht geprüft");
  assert.equal(intervalsConnectionDetail({ ...base, state: "error", last_error: null }), "Letzter Abruf fehlgeschlagen");
  assert.equal(intervalsConnectionDetail({ configured: false }), "API-Schlüssel nicht eingerichtet");
});
