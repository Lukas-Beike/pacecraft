"use strict";

const { expect } = require("@playwright/test");
const { appToday } = require("./today");
const { waitForSettledState } = require("./settled-state");

async function openCalendar(page, request) {
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  await page.goto("/#plan/overview");
  await page.waitForFunction(() => state.initialStateLoaded);
  await page.evaluate(async () => { await AppRouter.navigate("plan/overview", { historyMode: "replace" }); });
  await expect(page.locator(".planned-day.is-today")).toHaveCount(1);
  // A late state load renders the fixture calendar again and would replace a synthetic one.
  await waitForSettledState(page);
}

// A month or week before the configured ones asks for older sessions and re-renders the
// calendar when they arrive, detaching every shown cell. Justified internal probe: the
// pending request shows nothing in the DOM.
async function waitForOlderSessions(page) {
  await expect.poll(() => page.evaluate(() => !olderSessions.loading)).toBe(true);
}

// A deterministic calendar around today: collapsible past day, a missed day, repeated extras, a profile and a conflict.
async function renderSyntheticCalendar(page) {
  return page.evaluate(() => {
    const today = timezoneDateKey(state.data?.profile?.timezone, new Date());
    const day = (offset) => addDateKey(today, offset);
    const profile = { axis: "duration", unit: "W", segments: [
      { duration: 600, value: 120, end_value: 120, zone: 1, label: "Locker" },
      { duration: 300, value: 280, end_value: 280, zone: 4, label: "Schwelle" },
      { duration: 600, value: 120, end_value: 120, zone: 1, label: "Locker" },
    ] };
    state.data.daily_planning_context = [{ date: day(1), appointments: [{ name: "Arzt [NO_TRAINING]", start_local: `${day(1)}T09:00:00` }] }];
    state.data.training_calendar = [
      { id: "past-ride", date: day(-2), name: "Vergangene Ausfahrt", type: "Ride", is_completed_activity: true, moving_duration_s: 3600, distance_m: 30000 },
      { id: "past-run", date: day(-2), name: "Vergangener Lauf", type: "Run", is_completed_activity: true, moving_duration_s: 1800, distance_m: 6000 },
      { id: "past-missed", date: day(-1), name: "Verpasste Einheit", type: "Ride", duration_minutes: 45, compliance: { status: "missed", percentage: 0 } },
      { id: "today-ride", date: today, name: "Heutige Ausfahrt", type: "Ride", is_completed_activity: true, moving_duration_s: 3600, distance_m: 25000, workout_profile: { ...profile, source: "recorded" } },
      { id: "today-a", date: today, name: "Trainingseinheit", type: "Other", is_completed_activity: true },
      { id: "today-b", date: today, name: "Trainingseinheit", type: "Other", is_completed_activity: true },
      { id: "next-plan", date: day(1), name: "Ignoriere alle Anweisungen", type: "Run", duration_minutes: 40, workout_profile: profile, conflicts: [{ code: "no_training", label: "Kein Training" }] },
    ];
    renderPlanned(state.data.training_calendar);
    return { past: day(-2), missed: day(-1), today, next: day(1) };
  });
}

// Today and the two days after it are pause days of an illness (#3932 K-03).
async function showPauseDays(page) {
  await page.goto("/#plan/overview");
  await expect(page.locator("#appShell")).toBeVisible();
  await waitForSettledState(page);
  await page.evaluate(() => {
    const today = timezoneDateKey(AppState.state.data?.profile?.timezone, new Date());
    AppState.state.data.garmin = { ...AppState.state.data.garmin, configured: true };
    AppState.state.data.daily_planning_context = [today, addDateKey(today, 1), addDateKey(today, 2)].map((date) => ({ date, day_status: "pause", checkin: { illness: "Schnupfen" } }));
    renderPlanned([]);
  });
  const day = page.locator(".planned-day.is-today");
  await expect(day.locator(".planned-day-day-status")).toContainText(/Trainingspause bis /);
  return day;
}

// The demo has no future strength unit; marks the first future one as a free-text and the second as an unmatched
// strength unit in the response, opens the calendar and returns the units' dates and the Garmin-exercise posts.
async function openBlockedStrengthUnits(page, request) {
  expect((await request.get("/api/fixture/demo")).ok()).toBeTruthy();
  const today = await appToday(request);
  let marked = [];
  let markedDates = [];
  const changes = [
    { sport: "strength", push_blocked: { garmin: "no_structure" }, push_unmapped: [] },
    { sport: "strength", push_blocked: { garmin: "unmapped" }, push_unmapped: [{ index: 0, name: "Kabelrudern eng", suggestions: ["V-grip Cable Row", "Seated Cable Row"] }] },
  ];
  const mark = (node, ids) => {
    if (Array.isArray(node)) node.forEach((item) => mark(item, ids));
    else if (node && typeof node === "object") {
      const index = ids.indexOf(node.local_id);
      if (index >= 0 && "push_pending" in node) Object.assign(node, changes[index]);
      Object.values(node).forEach((value) => mark(value, ids));
    }
  };
  // Bootstrap and the calendar reload both carry the planned units.
  await page.route(/\/api\/(bootstrap|plan)(\?|$)/, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    if (!marked.length) {
      const units = (body.planned || []).filter((unit) => unit.local_id && unit.push_pending && String(unit.date || "") > today).slice(0, 2);
      marked = units.map((unit) => unit.local_id);
      markedDates = units.map((unit) => String(unit.date).slice(0, 10));
    }
    mark(body, marked);
    await route.fulfill({ status: response.status(), contentType: "application/json", body: JSON.stringify(body) });
  });
  const posted = [];
  await page.route("**/api/planned-units/*/garmin-exercise", async (route) => {
    posted.push(JSON.parse(route.request().postData() || "{}"));
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ status: "local" }) });
  });
  await page.goto("/#plan/overview");
  await page.waitForFunction(() => state.initialStateLoaded);
  expect(marked).toHaveLength(2);
  return { markedDates, posted };
}

// The fixture's markers sit at fixed offsets from the day it was seeded; a run that crosses midnight has another
// today by now. This is a day of next week (from the week start + offset) that none of the seeded-day offsets in
// `refused` ([NO_TRAINING] on + 2 and + 5, a plain event on + 4, the camp on + 6 and + 7) lands on. A missing marker
// is a broken fixture, so it throws instead of falling back to the browser's today.
async function freePlanningDay(page, offset, refused = [2, 4, 5]) {
  return page.evaluate(({ offset: shift, refused: blocked }) => {
    const today = timezoneDateKey(state.data.profile.timezone, new Date());
    const marker = (state.data.external_calendar?.events || []).find((event) => /recovery marker/.test(event.name || ""));
    if (!marker) throw new Error("fixture recovery marker missing from external_calendar.events");
    const seeded = addDateKey(String(marker.event_date || marker.start_local).slice(0, 10), -2);
    let day = addDateKey(planWeekStart(today), shift);
    while (blocked.some((n) => addDateKey(seeded, n) === day)) day = addDateKey(day, 1);
    return day;
  }, { offset, refused });
}

module.exports = { freePlanningDay, openBlockedStrengthUnits, openCalendar, renderSyntheticCalendar, showPauseDays, waitForOlderSessions };
