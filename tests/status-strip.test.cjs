const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, loadPublicScript } = require("./frontend-harness.cjs");

function loadStrip() {
  return loadPublicScript("status-strip.js", { document: { querySelector: () => null } });
}

function loadThresholdItem() {
  return extractFunctions("settings.js", ["zoneWarningLine", "thresholdStatusItem"]).thresholdStatusItem;
}

const item = (level, title) => ({ level, title });
// The strip runs in its own realm, so compare plain arrays.
const keys = (entries) => Array.from(entries, (entry) => entry.key);

test("the strip ranks notices by the athlete's order and shows only one as text", () => {
  const { statusStripItems } = loadStrip();
  const sources = new Map([
    ["thresholds", item("warning", "Schwellenwerte")],
    ["coach_error", item("critical", "Coach")],
    ["offline", item("warning", "Offline")],
    ["maintenance", item("critical", "Wartung")],
    ["openai", item("critical", "OpenAI")],
    ["provider", item("critical", "Anbindung")],
  ]);
  assert.deepEqual(keys(statusStripItems(sources)), ["maintenance", "offline", "openai", "coach_error", "provider", "thresholds"]);
});

test("the slim Intervals.icu line only shows when nothing more important does", () => {
  const { statusStripItems } = loadStrip();
  const sources = new Map([["intervals_key", item("info", "Intervals.icu-API-Schlüssel fehlt")]]);
  assert.deepEqual(keys(statusStripItems(sources)), ["intervals_key"]);
  sources.set("thresholds", item("warning", "Schwellenwerte"));
  assert.deepEqual(keys(statusStripItems(sources)), ["thresholds"]);
});

test("the loading notice stands alone", () => {
  const { statusStripItems } = loadStrip();
  const sources = new Map([["loading", item("working", "Lädt")], ["offline", item("warning", "Offline")]]);
  assert.deepEqual(keys(statusStripItems(sources)), ["loading"]);
});

test("unknown sources never reach the strip", () => {
  const { statusStripItems } = loadStrip();
  assert.equal(statusStripItems(new Map([["unknown", item("critical", "?")]])).length, 0);
});

test("the age of shown data reads as a short German label", () => {
  const { statusStandLabel } = loadStrip();
  const now = Date.UTC(2026, 10, 8, 12, 0, 0);
  const minutes = (count) => now - count * 60_000;
  assert.equal(statusStandLabel(null, now), "");
  assert.equal(statusStandLabel(minutes(0), now), "Stand gerade eben");
  assert.equal(statusStandLabel(minutes(12), now), "Stand vor 12 min");
  assert.equal(statusStandLabel(minutes(125), now), "Stand vor 2 h");
  assert.equal(statusStandLabel(minutes(60 * 24 * 3), now), "Stand vor 3 Tagen");
});

test("a stale threshold becomes one warning line that points to the profile", () => {
  const thresholdStatusItem = loadThresholdItem();
  assert.equal(thresholdStatusItem(null), null);
  assert.equal(thresholdStatusItem({ items: [] }), null);
  const one = thresholdStatusItem({ items: [{ label: "FTP Rad", value_text: "250 W", source_label: "Lokal", age_days: 70 }] });
  assert.equal(one.level, "warning");
  assert.match(one.detail, /FTP Rad 250 W · Lokal · 70 Tage alt/);
  assert.equal(one.action.href, "#more/profile");
  const many = thresholdStatusItem({ items: [{ label: "FTP Rad", value_text: "250 W", source_label: "Lokal" }, { label: "LTHR", value_text: "170 bpm", source_label: "Lokal" }] });
  assert.equal(many.detail, "2 Werte sind veraltet.");
});

test("a rate limit names its reason and the next attempt in plain German (#4735)", () => {
  const { rateLimitedLine } = extractFunctions("sync-status.js", ["rateLimitedLine"], { AppFormat: require("../public/format.js") });
  const options = { timeZone: "Europe/Berlin", now: Date.parse("2026-12-06T10:00:00Z") };
  // The same day reads as a time; another day with its date; without a time only the reason.
  assert.equal(rateLimitedLine("Garmin", "2026-12-06T14:42:00+00:00", options), "Garmin bremst Abrufe gerade (zu viele Anfragen) – nächster Versuch um 15:42.");
  assert.match(rateLimitedLine("Garmin", "2026-12-07T14:42:00+00:00", options), /^Garmin bremst Abrufe gerade \(zu viele Anfragen\) – nächster Versuch 07\.12\.2026, 15:42\.$/);
  assert.equal(rateLimitedLine("Garmin", null, options), "Garmin bremst Abrufe gerade (zu viele Anfragen).");
  assert.equal(rateLimitedLine("", "nonsense", options), "Der Anbieter bremst Abrufe gerade (zu viele Anfragen).");
});

test("a rate limit never raises the manual-attention banner, a rejected login does (#4735)", () => {
  const { providerRequiresManualAttention } = extractFunctions("sync-status.js", ["NON_RETRYABLE_PROVIDER_ERRORS", "TRANSIENT_LOCAL_PROVIDER_ERRORS", "providerErrorIsNonRetryable", "providerRequiresManualAttention"]);
  const entry = { configured: true, state: "partial" };
  assert.equal(providerRequiresManualAttention({ ...entry, error_code: "provider_error" }), true);
  assert.equal(providerRequiresManualAttention({ ...entry, error_code: "rate_limited" }), false);
  assert.equal(providerRequiresManualAttention({ ...entry, state: "error", error_code: "rate_limited" }), false);
  assert.equal(providerRequiresManualAttention({ ...entry, state: "error", error_code: "auth_required" }), true);
});

test("an active maintenance mode becomes a critical notice and ends with it", () => {
  const updates = [];
  const { renderSyncStatus } = extractFunctions("sync-status.js", ["renderSyncStatus", "renderMaintenanceStatus"], {
    state: { data: null },
    updateStatusSources: (change) => updates.push(change.maintenance),
  });
  renderSyncStatus({ maintenance: { active: true } });
  renderSyncStatus({ maintenance: { active: false } });
  renderSyncStatus({});
  assert.equal(updates[0].level, "critical");
  assert.equal(updates[0].title, "Wartungsmodus aktiv");
  assert.match(updates[0].detail, /Änderungen sind vorübergehend pausiert/);
  assert.deepEqual(updates.slice(1), [null, null]);
});

const ack = (signature, until) => ({ signature, until });

test("a scheduled retry or the Garmin key line does not resolve the problem an acknowledgement covers (#4736)", () => {
  const { providerProblemsResolved } = extractFunctions("sync-status.js", ["providerProblemsResolved"]);
  const retrying = { provider: "garmin", configured: true, state: "error", error_code: "rate_limited", next_retry_at: "2999-01-01T00:00:00Z" };
  assert.equal(providerProblemsResolved([retrying]), false);
  assert.equal(providerProblemsResolved([{ ...retrying, state: "stale" }, { provider: "wahoo", configured: true, state: "fresh" }]), false);
  assert.equal(providerProblemsResolved([{ ...retrying, state: "fresh" }, { provider: "wahoo", configured: false, state: "error" }]), true);
  // No read of the freshness is not a resolved problem.
  assert.equal(providerProblemsResolved(undefined), false);
});

test("an acknowledgement hides exactly the problems it was given for, until it expires (#4736)", () => {
  const { providerAttentionSignature, providerAckHides } = extractFunctions("sync-status.js", ["providerAttentionSignature", "providerAckHides"]);
  const garmin = { provider: "garmin", error_code: "rate_limited", state: "error" };
  const wahoo = { provider: "wahoo", error_code: "auth_required", state: "error" };
  const signature = providerAttentionSignature([garmin]);
  const now = 1_000_000;
  assert.equal(providerAckHides(ack(signature, now + 1), signature, now), true);
  // A new or additional problem, or another code or state, shows the banner again at once.
  assert.equal(providerAckHides(ack(signature, now + 1), providerAttentionSignature([garmin, wahoo]), now), false);
  assert.equal(providerAckHides(ack(signature, now + 1), providerAttentionSignature([{ ...garmin, state: "stale" }]), now), false);
  assert.equal(providerAckHides(ack(signature, now + 1), providerAttentionSignature([{ ...garmin, error_code: "auth_required" }]), now), false);
  // An expired or missing acknowledgement hides nothing; the order of the problems does not matter.
  assert.equal(providerAckHides(ack(signature, now), signature, now), false);
  assert.equal(providerAckHides(null, signature, now), false);
  assert.equal(providerAttentionSignature([garmin, wahoo]), providerAttentionSignature([wahoo, garmin]));
});
