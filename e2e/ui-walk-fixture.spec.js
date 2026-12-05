// --today pins this walk's day (#3200): its expectations depend on the week's completed runs.
const { test } = require("./helpers/today");
const { expectFixtureWalk } = require("./helpers/ui-walk");

// The fixture runs with the in-app Coach off, as in production (#4598): the walk skips the Coach's own steps
// as "coach off", as the real walk does, and coach-ui-walk.spec.js runs them with the Coach on.
test("@responsive every UI walk step passes on the fixture app", async ({ page, request }) => {
  await expectFixtureWalk(page, request, { coachOn: false });
});
