// Fixture: in-app Coach on (#4598).
// --today pins this walk's day (#3200): its expectations depend on the week's completed runs.
const { test } = require("./helpers/today");
const { expectFixtureWalk } = require("./helpers/ui-walk");

// The steps of the in-app Coach (its view and the steps flagged `coach`) run against the fixture with the Coach on.
test("@responsive every UI walk step of the Coach passes on the fixture app", async ({ page, request }) => {
  await expectFixtureWalk(page, request, { coachOn: true, only: (step) => step.coach || step.view === "coach" });
});
