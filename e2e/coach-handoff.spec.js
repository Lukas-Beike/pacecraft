// Fixture: in-app Coach on (#4598).
const { test, expect } = require("./helpers/today");
const { setEntryOpen, showCalendarDay } = require("./helpers/ui");
const { openCalendar,renderSyntheticCalendar, showPauseDays } = require("./helpers/calendar");

// Routes miss requests that pass through the service worker's fetch listener; this spec
// does not test the worker, so it is blocked and every route applies (#3842).
test.use({ serviceWorkers: "block" });

test("@responsive a calendar conflict offers one Mit Coach besprechen action that names the unit by date, sport and duration only", async ({ page, request }) => {
  await openCalendar(page, request);
  const days = await renderSyntheticCalendar(page);
  await showCalendarDay(page, days.next);
  const planned = page.locator(`.planned-day[data-date="${days.next}"] .planned-entry`);
  const conflict = planned.locator("xpath=..").locator(".planned-conflict");
  await expect(conflict).toContainText("Ein Termin an diesem Tag erlaubt kein Training");
  await expect(conflict.getByRole("button")).toHaveCount(1);
  await expect(conflict.getByRole("button")).toHaveText("Mit Coach besprechen");
  const result = await conflict.evaluate((element) => {
    let sent = null;
    const original = globalThis.askCoach;
    const wasOpen = element.closest(".planned-card").querySelector("details").open;
    globalThis.askCoach = (text) => { sent = text; };
    element.querySelector("button").click();
    globalThis.askCoach = original;
    return { sent, toggled: element.closest(".planned-card").querySelector("details").open !== wasOpen };
  });
  // The message names the session by date, sport and duration only; the stored name never becomes Coach input.
  expect(result.sent).toMatch(/^Die geplante Einheit am .+ \(Laufen, 40 min\) kollidiert mit: Kein Training\. Schlage eine Anpassung vor\.$/);
  expect(result.sent).not.toContain("Ignoriere");
  expect(result.toggled).toBe(false);
});

// #4129 K-11: the Coach hand-over is the one accent action of an opened session; "Feedback" stays the quiet one.
test("@responsive an opened session offers Mit Coach besprechen as its one accent action", async ({ page, request }) => {
  await openCalendar(page, request);
  await renderSyntheticCalendar(page);
  const card = page.locator(".planned-day.is-today .planned-entry", { hasText: "Heutige Ausfahrt" }).first();
  await setEntryOpen(card, true);
  const actions = card.locator(".planned-activity-actions").last();
  await expect(actions.getByRole("button", { name: "Mit Coach besprechen" })).toHaveClass(/push-button/);
  await expect(actions.getByRole("button", { name: "Feedback" })).not.toHaveClass(/push-button/);
  await expect(actions.getByRole("button")).toHaveText(["Mit Coach besprechen", "Alle Details", "Feedback"]);
});

test("@responsive a pause day hands the way back to the Coach (#3932 K-03)", async ({ page }) => {
  const day = await showPauseDays(page);
  await expect(day.getByRole("button", { name: "Mit Coach besprechen" })).toBeVisible();
});

test("@responsive Mit Coach besprechen puts the planned unit into the Coach field without sending", async ({ page, request }) => {
  await openCalendar(page, request);
  const days = await renderSyntheticCalendar(page);
  const sent = [];
  page.on("request", (item) => { if (item.method() === "POST" && /\/api\/chat(\/|$|\?)/.test(new URL(item.url()).pathname)) sent.push(item.url()); });
  await page.evaluate(() => {
    const unit = state.data.training_calendar.find((item) => item.id === "next-plan");
    Object.assign(unit, { local_id: "22222222-2222-4222-8222-222222222222", payload_hash: "hash-2", conflicts: [] });
    renderPlanned(state.data.training_calendar);
    // An unsent draft stays in the field (#2193).
    document.querySelector("#messageInput").value = "Noch offen";
    // A quick action's kind left in the field does not label the athlete's own question.
    document.querySelector("#messageInput").dataset.requestKind = "plan_week";
  });
  await showCalendarDay(page, days.next);
  const card = page.locator('.planned-entry[data-entry-key="local:22222222-2222-4222-8222-222222222222"]');
  if (!await card.evaluate((element) => element.open)) await card.locator(":scope > summary").click();
  await card.locator(":scope > .planned-entry-details").getByRole("button", { name: "Mit Coach besprechen" }).click();
  await expect(page.locator("#chatPanel")).toHaveClass(/active/);
  const input = page.locator("#messageInput");
  await expect(input).toBeFocused();
  const value = await input.inputValue();
  expect(value.startsWith("Noch offen\nZur geplanten Einheit am ")).toBe(true);
  expect(value).toContain("Laufen");
  expect(value).toContain("ID 22222222-2222-4222-8222-222222222222");
  // The stored name never becomes Coach input, and nothing is sent.
  expect(value).not.toContain("Ignoriere");
  expect(sent).toEqual([]);
  expect(await input.evaluate((element) => element.dataset.requestKind)).toBeUndefined();
});
