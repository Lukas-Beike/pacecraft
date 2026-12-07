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
  const context = extractFunctions("views.js", ["PROFILE_SPORT_LABELS", "profileSportsLabel", "PROFILE_TRAINING_MODEL_LABELS", "PROFILE_SUMMARY_EMPTY", "PROFILE_SUMMARY_GOALS_LENGTH", "profileGoalsLine", "profilePreferencesLine", "profileSleepTarget", "profileWakeTime", "profileSleepLine", "profileSummaries"]);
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

test("a planned bedtime shows the sleep window with the computed wake time (#4802)", () => {
  const summary = (profile) => profileSummaries({ name: "Ada", ...profile }).profileSummary;
  assert.equal(summary({ planned_bedtime: "22:30", sleep_target_hours: "8" }), "Ada · Schlaf 22:30–06:30");
  assert.equal(summary({ planned_bedtime: "23:45", sleep_target_hours: "7.5" }), "Ada · Schlaf 23:45–07:15");
  // Without a bedtime the target alone, without a target nothing.
  assert.equal(summary({ planned_bedtime: "", sleep_target_hours: "8" }), "Ada · Schlafziel 8 h");
  assert.equal(summary({ planned_bedtime: "22:30" }), "Ada");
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
