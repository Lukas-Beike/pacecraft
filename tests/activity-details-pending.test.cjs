const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions } = require("./frontend-harness.cjs");

// #4755: a session whose details are still loading says what is missing and when the next try is.
const { pendingDetailsLine } = extractFunctions("activity-details.js", ["PENDING_KINDS", "pendingDetailsLine"], { AppFormat: require("../public/format.js") });
const options = { timeZone: "Europe/Berlin", now: Date.parse("2026-12-06T10:00:00Z") };

test("the pending line names the missing kinds and the next automatic try", () => {
  const entry = { provider: "garmin", label: "Garmin Connect", pending: { missing: ["streams", "laps"], next_try_at: "2026-12-06T14:42:00+00:00" } };
  assert.equal(pendingDetailsLine(entry, options), "Garmin Connect: Detaildaten werden noch geladen (es fehlen Verlaufsdaten, Runden) – nächster Versuch um 15:42.");
  // Another day names the date; no time means the next Garmin read.
  assert.match(pendingDetailsLine({ ...entry, pending: { missing: ["laps"], next_try_at: "2026-12-07T14:42:00+00:00" } }, options), /nächster Versuch 07\.12\.2026, 15:42\.$/);
  assert.equal(pendingDetailsLine({ ...entry, pending: { missing: [], next_try_at: null } }, options), "Garmin Connect: Detaildaten werden noch geladen – nächster Versuch beim nächsten Abruf.");
});
