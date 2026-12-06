// --today pins this walk's day (#3200): its expectations depend on the week's completed runs.
const { test } = require("./helpers/today");
const { expectFixtureWalk } = require("./helpers/ui-walk");

test("@responsive every UI walk step passes on the fixture app", async ({ page, request }) => {
  await expectFixtureWalk(page, request);
});
