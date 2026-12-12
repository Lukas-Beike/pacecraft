"use strict";

const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { expect, test } = require("./today");

// #3067: every step of the post-release walk runs against the fixture app, so a step whose selector
// or kind does not match the app's markup fails here and not first in production (#3065).
// A step the fixture cannot satisfy is named with its reason; it must keep skipping for that reason.
const FIXTURE_SKIPS = {
  // The fixture keeps no Garmin activities, so it has no long session (#4912).
  "Ernährung: Verpflegung lange Einheiten": /^skip \(not found \(no long session in 8 weeks\)\)$/,
  // The same long session is missing for its stomach line (#4925).
  "Ernährung: Magen-Verträglichkeit": /^skip \(not found \(no long session in 8 weeks\)\)$/,
  // The fixture has no A race in its calendar and stores no plan (#4913).
  "Ernährung: Rennwoche": /^skip \(not found \(no race in the next 8 days\)\)$/,
};

// Walks the fixture app's UI walk steps and expects every step to pass and a named one to skip for its
// reason. `only` limits the walk to the steps it accepts.
async function expectFixtureWalk(page, request, { only = () => true } = {}) {
  const { VIEWS, STEPS, runStep } = await import(pathToFileURL(path.join(__dirname, "..", "..", "scripts", "ui_walk.mjs")).href);
  // Every step of every view runs in one test, so its time grows with STEPS: with the step test steps
  // (#3833) it took 52 to 61 s in six local runs, so at least 90 s (the slowest plus half again), and
  // a budget per step keeps the margin as steps are added (#3866).
  test.setTimeout(Math.max(90_000, STEPS.length * 6_000));
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  // Only a release image carries the changelog (#2899); a release of only tooling changes still shows its entry.
  await page.context().route("**/changelog.json", (route) => route.fulfill({ json: { releases: [{ version: "9.9.9", commits: ["build(quality): a fixture change (#1)"] }] } }));
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.waitForFunction(() => AppState.state.initialStateLoaded);
  const steps = STEPS.filter(only);
  const outcomes = new Map();
  for (const route of VIEWS) {
    await page.evaluate((next) => new Promise((resolve) => {
      document.addEventListener("app:route-rendered", resolve, { once: true });
      setTimeout(resolve, 15000);
      if (globalThis.location.hash === `#${next}`) globalThis.location.hash = "";
      globalThis.location.hash = next;
    }), route);
    for (const step of steps.filter((item) => item.view === route && !outcomes.has(item.name))) {
      const outcome = await runStep(page, step);
      const why = outcome.why ? " (" + outcome.why + ")" : "";
      outcomes.set(step.name, outcome.status + why);
    }
  }
  // A named step must skip for its reason, every other step must pass; an unexpected pass fails too.
  const differs = (step, outcome) => (FIXTURE_SKIPS[step.name] ? !FIXTURE_SKIPS[step.name].test(outcome) : outcome !== "ok");
  const differing = steps
    .map((step) => [step, outcomes.get(step.name)])
    .filter(([step, outcome]) => differs(step, outcome))
    .map(([step, outcome]) => `${step.name}: ${outcome}`);
  // One line, so a CI summary that keeps only the first line still names the steps.
  expect(outcomes.size).toBe(steps.length);
  expect(differing, `differing steps: ${differing.join(" | ")}`).toEqual([]);
}

module.exports = { expectFixtureWalk };
