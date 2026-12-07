const assert = require("node:assert/strict");
const { test } = require("node:test");
const { extractFunctions, loadPublicScript, FakeElement, fakeDocument, textOf } = require("./frontend-harness.cjs");

function helpers() {
  return extractFunctions("plan-views.js", [
    "CALENDAR_MARKERS", "MARKER_WORD_GAP", "calendarMarkerSource", "CALENDAR_MARKER_PATTERN", "PLANNED_RAIN_FLAG_MIN_PERCENT", "PLANNED_UV_FLAG_MIN",
    "PLANNED_AQI_FLAG_MIN", "PLANNED_CAMS_POLLEN_FLAG_MIN", "PLANNED_DAY_STATUS_LABELS",
    "stripCalendarMarkers", "calendarMarkerKeys", "plannedDayStatusLabel", "plannedDayNoteSpecs", "plannedConflictLabels", "plannedAppointmentLabel",
  ]);
}

// vm contexts have their own Array/Object prototypes; normalise before deep comparison.
const plain = (value) => JSON.parse(JSON.stringify(value));

test("raw calendar marker tokens are removed from appointment labels", () => {
  const { stripCalendarMarkers, plannedAppointmentLabel } = helpers();
  assert.equal(stripCalendarMarkers("Arzt [NO_TRAINING]  [short_only] Termin"), "Arzt Termin");
  assert.equal(stripCalendarMarkers("[NO_INTENSITY]"), "");
  assert.equal(
    plannedAppointmentLabel({ name: "Physio [NO_INTENSITY]", start_local: "2026-10-10T08:30:00" }),
    "Physio · 08:30",
  );
  assert.equal(plannedAppointmentLabel({ name: "[SHORT_ONLY]", all_day: true }), "Trainingstermin · ganztägig");
});

test("marker flags and raw tokens both map to marker keys in a stable order", () => {
  const { calendarMarkerKeys } = helpers();
  assert.deepEqual(plain(calendarMarkerKeys({ short_only: true, no_training: true })), ["no_training", "short_only"]);
  assert.deepEqual(plain(calendarMarkerKeys({ name: "Sauna [NO_INTENSITY]" })), ["no_intensity"]);
  assert.deepEqual(plain(calendarMarkerKeys({ name: "Ruhig", no_training: false })), []);
  assert.deepEqual(plain(calendarMarkerKeys(null)), []);
});

test("day notes show competition, confirmed rest status and one calendar line with deduplicated markers", () => {
  const { plannedDayNoteSpecs } = helpers();
  const specs = plannedDayNoteSpecs(
    {
      day_status: "rest",
      no_training: true,
      appointments: [{ name: "Arzt [NO_TRAINING]", no_training: true, training_relevant: false }],
    },
    [
      { event_date: "2026-10-10", name: "Stadtlauf", priority: "A" },
      { event_date: "2026-10-11", name: "Anderer Tag", priority: "C" },
    ],
    "2026-10-10",
  );
  assert.deepEqual(plain(specs), [
    { kind: "competition", icon: "🏁", text: "A-Wettkampf: Stadtlauf" },
    { kind: "day-status", icon: "", text: "Ruhetag geplant" },
    { kind: "calendar", icon: "📅", text: "Arzt · Kein Training" },
  ]);
});

test("pause status and unknown status values are handled explicitly", () => {
  const { plannedDayStatusLabel, plannedDayNoteSpecs } = helpers();
  assert.equal(plannedDayStatusLabel("pause"), "Trainingspause");
  assert.equal(plannedDayStatusLabel("unknown"), null);
  assert.equal(plannedDayStatusLabel("constructor"), null);
  assert.deepEqual(plain(plannedDayNoteSpecs({}, [], "2026-10-10")), []);
});

test("conflicts use the backend labels as text, skip empty entries and drop duplicates", () => {
  const { plannedConflictLabels } = helpers();
  assert.deepEqual(
    plain(plannedConflictLabels([
      { code: "short_only", label: "Nur kurze Einheiten" },
      { code: "competition_ab", label: "" },
      { code: "short_only", label: "Nur kurze Einheiten" },
      null,
    ])),
    ["Nur kurze Einheiten"],
  );
  assert.deepEqual(plain(plannedConflictLabels(undefined)), []);
});

test("tolerant marker spellings are stripped and detected like the backend", () => {
  const { stripCalendarMarkers, calendarMarkerKeys, plannedAppointmentLabel } = helpers();
  assert.equal(stripCalendarMarkers("Arzt (NO TRAINING) Termin"), "Arzt Termin");
  assert.equal(stripCalendarMarkers("Physio [NO-TRAINING]"), "Physio");
  assert.equal(stripCalendarMarkers("Sauna [ no intensity ]"), "Sauna");
  assert.equal(stripCalendarMarkers("Lauf (short-only] Termin"), "Lauf Termin");
  assert.equal(stripCalendarMarkers("Kurs [NOTRAINING]"), "Kurs");
  assert.equal(stripCalendarMarkers("Stadtlauf Termin"), "Stadtlauf Termin");
  assert.equal(stripCalendarMarkers("NO TRAINING ohne Klammern"), "NO TRAINING ohne Klammern");
  assert.deepEqual(plain(calendarMarkerKeys({ name: "Arzt (NO TRAINING)" })), ["no_training"]);
  assert.deepEqual(plain(calendarMarkerKeys({ name: "Lauf [short_only" })), []);
  assert.equal(
    plannedAppointmentLabel({ name: "Physio (No-Intensity)", start_local: "2026-10-10T08:30:00" }),
    "Physio · 08:30",
  );
});

test("each calendar marker is named in German on the day note", () => {
  const { plannedDayNoteSpecs } = helpers();
  const labels = { "[NO_TRAINING]": "Kein Training", "[NO_INTENSITY]": "Keine Intensität", "[SHORT_ONLY]": "Nur kurze Einheiten" };
  for (const [token, label] of Object.entries(labels)) {
    const [note] = plannedDayNoteSpecs({ appointments: [{ name: `Kurs ${token}` }] }, [], "2026-10-10");
    assert.equal(note.text, `Kurs · ${label}`, token);
  }
});

test("a badge shows its text as text and hides its glyph from screen readers", () => {
  const { calendarBadge, calendarBadgeRow } = extractFunctions("plan-views.js", ["calendarBadge", "calendarBadgeRow"], {
    document: { createElement: (tag) => new FakeElement(tag) },
  });
  const badge = calendarBadge({ kind: "calendar", icon: "*", text: "<img src=x onerror=alert(1)>" });
  assert.equal(badge.className, "planned-badge is-calendar");
  assert.equal(badge.children[0].attributes["aria-hidden"], "true");
  assert.equal(badge.children[1], "<img src=x onerror=alert(1)>");
  const row = calendarBadgeRow([{ kind: "calendar", text: "A" }, { kind: "day-status", text: "B" }]);
  assert.equal(row.className, "planned-badges");
  assert.deepEqual(row.children.map((child) => child.className), ["planned-badge is-calendar", "planned-badge is-day-status"]);
});

test("the infection hint names only each unusual value and its usual range, and only on a hint", () => {
  const { infectionHintText } = extractFunctions("plan-views.js", ["calendarMetricNumber", "infectionHintText"], {
    AppFormat: { number: (value, { digits }) => value.toFixed(digits).replace(".", ",") },
  });
  const signals = [
    { label: "Atemfrequenz", value: 16.2, unit: "brpm", lower: 14, upper: 15, source: "Garmin Connect", unusual: true },
    { label: "Ruhepuls", value: 53, unit: "bpm", lower: 48, upper: 50, source: "Garmin Connect", unusual: true },
    // A value inside its usual range is not listed.
    { label: "HRV", value: 64, unit: "ms", lower: 60, upper: 70, source: "Garmin Connect", unusual: false },
  ];
  assert.equal(
    infectionHintText({ status: "hint", signals, limits: "Keine Diagnose." }),
    "Infekt-Hinweis: Atemfrequenz 16,2/min (üblich 14–15) · Ruhepuls 53 bpm (üblich 48–50)",
  );
  assert.equal(infectionHintText({ status: "none", signals }), "");
  assert.equal(infectionHintText(undefined), "");
});

// #3821: "Mir geht's gut" hides the hint for its day, "Ich bin krank" records illness with a receipt and undo.
function hintNote({ fail = null } = {}) {
  const calls = [];
  const announced = [];
  const helpers = extractFunctions("plan-views.js", ["calendarMetricNumber", "infectionHintText", "infectionHintDismissed", "infectionHintReceipts", "INFECTION_SYMPTOMS", "infectionHintNote", "plannedMoveUndo"], {
    document: fakeDocument(),
    AppFormat: { number: (value, { digits }) => value.toFixed(digits).replace(".", ",") },
    api: async (path, options) => {
      calls.push([path, options.method, options.body]);
      if (fail) throw fail;
      return path.endsWith("/ill") ? { status: "ok", change: { id: "c1", after_hash: "h1" } } : { status: "ok" };
    },
    isSessionEndedError: () => false,
    announcePlanChange: (text) => announced.push(text),
    showPlannedDay: () => {},
    load: async () => calls.push(["load"]),
  });
  const hint = { status: "hint", signals: [{ label: "Ruhepuls", value: 53, unit: "bpm", lower: 48, upper: 50, unusual: true }] };
  return { ...helpers, calls, announced, hint };
}
const buttons = (note) => note.descendants().filter((node) => node.tag === "button");

test("the infection hint offers 'Mir geht's gut' (neutral) and 'Ich bin krank' (filled) side by side", () => {
  const { infectionHintNote, hint } = hintNote();
  const note = infectionHintNote(hint, "2026-11-21", false);
  assert.equal(note.dataset.infectionHint, "");
  assert.equal(textOf(note.children[0]), "Infekt-Hinweis: Ruhepuls 53 bpm (üblich 48–50)");
  assert.equal(note.children[1].className, "coach-action-card-actions infection-hint-actions");
  assert.deepEqual(buttons(note).map((button) => [textOf(button), button.className]), [["Mir geht's gut", "secondary-button"], ["Ich bin krank", ""]]);
  // A day that already reports illness keeps the values without the question.
  assert.deepEqual(buttons(infectionHintNote(hint, "2026-11-21", true)), []);
  assert.equal(infectionHintNote({ status: "none", signals: [] }, "2026-11-21", false), null);
});

test("a 'keine' or 'nein' illness answer still asks the infection hint question", () => {
  const { reportsComplaint } = extractFunctions("plan-views.js", ["NO_COMPLAINT_ANSWERS", "reportsComplaint"]);
  for (const answer of ["", "nein", "Keine.", " kein ", "gesund", "n/a"]) assert.equal(reportsComplaint(answer), false, answer);
  for (const answer of ["Halsweh", "krank", "Schnupfen; Fieber"]) assert.equal(reportsComplaint(answer), true, answer);
});

test("'Mir geht's gut' hides the hint for that day only", async () => {
  const { infectionHintNote, hint, calls, announced } = hintNote();
  const [well] = buttons(infectionHintNote(hint, "2026-11-21", false));
  await well.fire("click");
  assert.deepEqual(calls, [["/api/infection-hint/well", "POST", "{\"date\":\"2026-11-21\"}"]]);
  assert.deepEqual(announced, ["Infekt-Hinweis für heute ausgeblendet"]);
  assert.equal(infectionHintNote(hint, "2026-11-21", false), null);
  // A new hint on a later day shows again.
  assert.notEqual(infectionHintNote(hint, "2026-11-22", false), null);
});

const symptomInputs = (note) => note.descendants().filter((node) => node.tag === "input");

test("'Ich bin krank' expands the card into nine symptom chips and 'Bestätigen' without saving yet", async () => {
  const { infectionHintNote, hint, calls } = hintNote();
  const note = infectionHintNote(hint, "2026-11-21", false);
  await buttons(note)[1].fire("click");
  assert.deepEqual(calls, []);
  assert.deepEqual(symptomInputs(note).map((input) => input.value), ["schnupfen", "halsschmerzen", "husten", "kopfschmerzen", "fieber", "gliederschmerzen", "muedigkeit", "brust_atemnot", "magen_darm"]);
  assert.equal(textOf(note.children[1]), "SchnupfenHalsschmerzenHustenKopfschmerzenFieberGliederschmerzenMüdigkeit/AbgeschlagenheitDruck auf der Brust/AtemnotMagen-DarmBestätigen");
  assert.deepEqual(buttons(note).map((button) => textOf(button)), ["Bestätigen"]);
});

test("'Bestätigen' saves the selected symptoms, and none selected saves an empty list", async () => {
  for (const [picked, expected] of [[[1, 4], ["halsschmerzen", "fieber"]], [[], []]]) {
    const { infectionHintNote, hint, calls } = hintNote();
    const note = infectionHintNote(hint, "2026-11-21", false);
    await buttons(note)[1].fire("click");
    for (const index of picked) symptomInputs(note)[index].checked = true;
    await buttons(note)[0].fire("click");
    assert.deepEqual(calls, [["/api/infection-hint/ill", "POST", JSON.stringify({ date: "2026-11-21", symptoms: expected })], ["load"]]);
  }
});

test("'Ich bin krank' shows the receipt with undo, and undo takes it back", async () => {
  const { infectionHintNote, hint, calls } = hintNote();
  const note = infectionHintNote(hint, "2026-11-21", false);
  await buttons(note)[1].fire("click");
  await buttons(note)[0].fire("click");
  assert.deepEqual(calls, [["/api/infection-hint/ill", "POST", "{\"date\":\"2026-11-21\",\"symptoms\":[]}"], ["load"]]);
  // After the reload the day reports illness: the receipt and its undo stay.
  const ill = infectionHintNote(hint, "2026-11-21", true);
  const [undo] = buttons(ill);
  assert.equal(textOf(ill.children[1]), "Krankheit für heute gespeichert. Rückgängig");
  await undo.fire("click");
  assert.deepEqual(calls.slice(2), [["/api/change-history/undo", "POST", JSON.stringify({ change_id: "c1", expected_current_hash: "h1" })], ["load"]]);
  assert.equal(textOf(infectionHintNote(hint, "2026-11-21", false).children[2]), "Zurückgenommen.");
});

test("offline, an answer is not queued: the note stays and shows the network message", async () => {
  const offline = Object.assign(new Error("Keine Verbindung zum Server."), { status: 0, reason: "network_error" });
  const { infectionHintNote, hint, calls } = hintNote({ fail: offline });
  const note = infectionHintNote(hint, "2026-11-21", false);
  const [well, sick] = buttons(note);
  await sick.fire("click");
  await buttons(note)[0].fire("click");
  assert.deepEqual(calls, [["/api/infection-hint/ill", "POST", "{\"date\":\"2026-11-21\",\"symptoms\":[]}"]]);
  assert.equal(textOf(note.children[2]), "Keine Verbindung zum Server.");
  assert.equal(well.disabled || sick.disabled, false);
  await well.fire("click");
  assert.notEqual(infectionHintNote(hint, "2026-11-21", false), null);
});

test("a rest day is planned only while no session, shown or hidden by the filter, stands on the day", () => {
  const { plannedDayNoteSpecs } = helpers();
  const withSession = plannedDayNoteSpecs({ day_status: "rest" }, [], "2026-10-10", true);
  assert.deepEqual(plain(withSession), []);
  assert.deepEqual(plain(plannedDayNoteSpecs({ day_status: "rest" }, [], "2026-10-10", false)), [{ kind: "day-status", icon: "", text: "Ruhetag geplant" }]);
  assert.deepEqual(plain(plannedDayNoteSpecs({ day_status: "pause" }, [], "2026-10-10", true)), [{ kind: "day-status", icon: "", text: "Trainingspause" }]);
});

test("a competition goal is shown as a duration only when it is a time", () => {
  const { competitionGoal } = extractFunctions("plan-views.js", ["competitionGoal"], { AppFormat: require("../public/format.js") });
  assert.equal(competitionGoal("Unter 45 Minuten"), "Unter 45 Minuten");
  assert.equal(competitionGoal(null), null);
  assert.equal(competitionGoal("01:45:00"), competitionGoal("1:45:00"));
  assert.notEqual(competitionGoal("01:45:00"), "01:45:00");
  // Two parts are ambiguous (3:30 is hours and minutes for a marathon), so they stay as written.
  assert.equal(competitionGoal("3:30"), "3:30");
});

// WCAG 4.1.2: a <summary> holds no interactive content. The warning and its buttons sit beside the card's
// details in an action row that stays shown while the card is closed.
function renderedCards() {
  const document = fakeDocument();
  const globals = { document, state: { data: { garmin: { configured: true }, profile: {}, provider_labels: {} } }, console };
  loadPublicScript(["format.js"], globals);
  extractFunctions("views.js", ["timezoneDateKey", "dateFromKey", "addDateKey"], globals);
  const context = loadPublicScript(["plan-views.js"], globals);
  Object.assign(context, {
    activitySportLabel: () => "Kraft",
    providerIds: () => ({ intervals: "intervals", garmin: "garmin", wahoo: "wahoo" }),
    messageActionButton: () => context.h("button", { type: "button" }, "Bearbeiten"),
    openCompetitionDialog: () => {},
    dateLabel: (value) => value,
    distanceLabel: (value) => String(value),
  });
  return context;
}

const INTERACTIVE = new Set(["button", "a", "input", "select", "textarea"]);
const interactiveInSummaries = (root) => [root, ...root.descendants()].filter((node) => node.tag === "summary")
  .flatMap((summary) => summary.descendants().filter((node) => INTERACTIVE.has(node.tag)));

test("a calendar card keeps its warning and buttons beside the details, not in the summary", () => {
  const context = renderedCards();
  const entry = {
    local_id: "u1", name: "Kraft", sport: "strength", conflicts: [{ code: "no_training", label: "Kein Training" }],
    push_blocked: { garmin: "unmapped" }, push_unmapped: [{ index: 0, name: "Rudern", suggestions: ["V-grip"] }],
  };
  const wrapper = context.renderPlannedEntry(entry, "2099-01-02", "2099-01-01", {}, true);
  const [details, actions] = wrapper.children;
  assert.equal(details.tag, "details");
  assert.equal(actions.className, "planned-card-actions");
  assert.deepEqual(interactiveInSummaries(wrapper), []);
  const labels = actions.descendants().filter((node) => node.tag === "button").map((node) => node.textContent);
  // Without its stored version a unit has no day strip, so the conflict hint stands alone.
  assert.deepEqual(labels, ["V-grip", "Zuordnen"]);
  const hint = context.plannedConflict({ ...entry, payload_hash: "h1" });
  const move = hint.descendants().filter((node) => node.tag === "button");
  assert.deepEqual(move.map((node) => node.textContent), ["Verschieben"]);
});

test("a competition's pencil and source sit beside its details, not in the summary", () => {
  const context = renderedCards();
  const card = context.competitionCard({ id: "a", name: "Test", event_date: "2099-01-02", priority: "A", sport: "run" }, "2099-01-01", new Set());
  assert.deepEqual(interactiveInSummaries(card), []);
  const row = card.children.find((node) => node.className === "competition-card-source");
  assert.equal(row.descendants().filter((node) => node.tag === "button").length, 1);
});

test("a planning receipt shows the plan checks' notes the write returned (#4404 G4)", () => {
  const notes = extractFunctions("shared.js", ["groupPlanNotes", "appendPlanNotes", "weekMonday", "planNoteWhen"], { AppFormat: require("../public/format.js"), document: fakeDocument() });
  const { libraryReceiptLine } = extractFunctions("plan-views.js", ["libraryReceipts", "libraryReceiptLine"], { appendPlanNotes: notes.appendPlanNotes, document: fakeDocument() });
  const status = new FakeElement("p");
  // A planning route returns the findings as the guard made them: the severity sits in the evidence.
  const notes_ = [
    { code: "run_spike", blocking: false, dates: ["2099-01-03"], evidence: { severity: "warning" } },
    { code: "back_to_back_hard", blocking: false, dates: ["2099-01-03"], evidence: {} },
    { code: "illness_hard", blocking: true, dates: ["2099-01-04"], evidence: {} },
    { code: "unknown_code", blocking: false, dates: [], evidence: {} },
  ];
  libraryReceiptLine(status, "w1", { text: "Eingeplant: Do 4.12.", notes: notes_ });
  const lines = status.children.filter((node) => node.className?.startsWith?.("message-plan-note"));
  assert.deepEqual(lines.map((line) => line.className), ["message-plan-note is-warning", "message-plan-note", "message-plan-note is-warning"]);
  assert.match(textOf(lines[0]), /^Warnung: Laufsprung am .+ \(Beobachtungsstudie, mittlere Evidenz\)\.$/);
  assert.match(textOf(lines[1]), /^Hinweis: Harte Tage in Folge am .+ \(Praxisbasiert\)\.$/);
  assert.match(textOf(lines[2]), /^Warnung: Belastung bei Krankheit am /);
  // Without notes the receipt is its text alone.
  const plain = new FakeElement("p");
  libraryReceiptLine(plain, "w1", { text: "Eingeplant: Do 4.12." });
  assert.equal(plain.children.filter((node) => node.className?.startsWith?.("message-plan-note")).length, 0);
});

test("the Plan-Prüfung card shows one line per finding: no prefix, short dates, the basis behind an info button", () => {
  const bound = [];
  const notes = extractFunctions("shared.js", ["groupPlanNotes", "appendPlanNotes", "weekMonday", "PLAN_NOTE_SHORT_DATE", "planNoteInfoId", "shortPlanNoteDay", "compactPlanNote", "planNoteWhen"], { AppFormat: require("../public/format.js"), document: fakeDocument(), bindAnalysisPopover: (button, info) => bound.push([button, info]) });
  const node = new FakeElement("div");
  notes.appendPlanNotes(node, [{ code: "run_spike", dates: ["2099-01-03"], severity: "warning" }, { code: "back_to_back_hard", dates: ["2099-01-04", "2099-01-05"], severity: "notice" }], { compact: true });
  const lines = node.children.filter((child) => child.className?.startsWith?.("message-plan-note"));
  assert.equal(lines.length, 2);
  assert.equal(textOf(lines[0]).startsWith("Warnung: Laufsprung am 03.01.i"), true);
  assert.equal(textOf(lines[1]).startsWith("Harte Tage in Folge am 04.01., 05.01.i"), true);
  assert.doesNotMatch(textOf(lines[1]), /Hinweis|2099|Praxisbasiert\)/);
  // The basis is the info text, not part of the line.
  assert.equal(bound.length, 2);
  assert.equal(textOf(bound[1][1]), "Praxisbasiert");
});

function planNoteRenderer() {
  return extractFunctions("shared.js", ["groupPlanNotes", "appendPlanNotes", "weekMonday", "planNoteWhen"], { AppFormat: require("../public/format.js"), document: fakeDocument() });
}

test("plan notes render safe labels, dates, evidence and warning emphasis", () => {
  const node = new FakeElement("div");
  planNoteRenderer().appendPlanNotes(node, [
    { code: "run_spike", dates: ["2026-11-02"], severity: "warning" },
    { code: "back_to_back_hard", dates: [], severity: "notice" },
    { code: "load_spike", dates: [], severity: "notice" },
    { code: "weekly_load_rise", dates: [], severity: "notice" },
    { code: "load_unknown", dates: [], severity: "notice" },
    { code: "calendar_load", dates: ["2026-11-03"], severity: "notice" },
  ]);
  assert.equal(node.children[0].className, "message-plan-note is-warning");
  assert.match(node.children[0].textContent, /Warnung: Laufsprung am 02\.11\.2026 \(Beobachtungsstudie/);
  assert.match(node.children[1].textContent, /Hinweis: Harte Tage in Folge \(Praxisbasiert\)\./);
  assert.match(node.children[2].textContent, /Hinweis: Lastsprung \(Aus Distanzstudien übertragen/);
  assert.match(node.children[3].textContent, /Hinweis: Wochenlast steigt/);
  assert.match(node.children[4].textContent, /Hinweis: Last unbekannt/);
  assert.match(node.children[5].textContent, /Hinweis: Kalender und Einheit am 03\.11\.2026 \(/);
});

test("repeated plan notes condense to one line, distribution weeks by their first day (#2617)", () => {
  const { appendPlanNotes } = planNoteRenderer();
  const node = new FakeElement("div");
  const week = (start) => [0, 1, 2, 3, 4].map((offset) => `2026-11-${String(start + offset).padStart(2, "0")}`);
  appendPlanNotes(node, [16, 23, 9].map((start) => ({ code: "intensity_distribution", dates: week(start), severity: "notice" }))
    .concat([{ code: "calendar_load", dates: ["2026-11-05"], severity: "notice" },
      { code: "calendar_load", dates: ["2026-11-03", "2026-11-05"], severity: "notice" }]));
  assert.equal(node.children.length, 2);
  assert.equal(node.children[0].textContent, "Hinweis: Intensitätsverteilung in den Wochen ab 09.11.2026, 16.11.2026, 23.11.2026 (Praxisbasierte Referenzbereiche).");
  assert.match(node.children[1].textContent, /^Hinweis: Kalender und Einheit am 03\.11\.2026, 05\.11\.2026 \(/);
  const single = new FakeElement("div");
  appendPlanNotes(single, [{ code: "intensity_distribution", dates: week(16), severity: "notice" }]);
  assert.match(single.children[0].textContent, /Intensitätsverteilung in der Woche ab 16\.11\.2026 \(/);
  // A note dated on a Sunday names its week by the Monday before (#3931).
  const sunday = new FakeElement("div");
  appendPlanNotes(sunday, [{ code: "intensity_distribution", dates: ["2026-11-22"], severity: "notice" }]);
  assert.match(sunday.children[0].textContent, /in der Woche ab 16\.11\.2026 \(/);
});

test("the week's plan check takes each finding with its days in that week (#4404 G5)", () => {
  const { planCheckFindingsOfWeek } = extractFunctions("plan-views.js", ["planCheckFindingsOfWeek"], { addDateKey: (key, days) => new Date(Date.parse(`${key}T00:00:00Z`) + days * 864e5).toISOString().slice(0, 10) });
  const findings = [
    { code: "back_to_back_hard", dates: ["2099-01-04", "2099-01-05", "2099-01-12"] },
    { code: "intensity_distribution", dates: ["2099-01-12", "2099-01-06"] },
    { code: "load_unknown", dates: [] },
    { code: "run_spike", dates: ["2099-01-20"] },
  ];
  // The week of Monday 2099-01-05: the pair keeps its day in the week, the distribution note
  // belongs to the week of its first day, an undated finding shows only in this week.
  assert.deepEqual(JSON.parse(JSON.stringify(planCheckFindingsOfWeek(findings, "2099-01-05", true))), [
    { code: "back_to_back_hard", dates: ["2099-01-05"] },
    { code: "load_unknown", dates: [] },
  ]);
  assert.deepEqual(JSON.parse(JSON.stringify(planCheckFindingsOfWeek(findings, "2099-01-12", false))), [
    { code: "back_to_back_hard", dates: ["2099-01-12"] },
    { code: "intensity_distribution", dates: ["2099-01-12"] },
  ]);
});

// #4580: the key session override of a run or ride, a segmented choice saved with the focus fields.
test("the key session choice saves true, false or null with the focus fields and undoes a failed save", async () => {
  const { h: plainH } = extractFunctions("components.js", ["h", "SVG_NS", "svgNode"], { document: fakeDocument() });
  const h = (...args) => Object.assign(plainH(...args), { closest: () => null });
  const calls = [];
  let fail = false;
  const { plannedFocusForm, keySessionChoice } = extractFunctions("plan-views.js", [
    "FOCUS_LABELS", "STRENGTH_INTENSITY_LABELS", "FOCUS_OPTIONS", "focusSport", "plannedEntryKey", "plannedFocusStatuses", "refreshFocusChip", "focusSelect",
    "KEY_SESSION_CHOICES", "keySessionChoice", "keySessionControl", "plannedFocusForm",
  ], {
    h, plannedFocusStatuses: new Map(),
    api: async (path, options) => {
      calls.push([path, JSON.parse(options.body)]);
      if (fail) throw new Error("Nicht gespeichert");
    },
  });
  assert.deepEqual(plain([undefined, null, true, false].map((key_session) => keySessionChoice({ key_session }))), ["auto", "auto", "yes", "no"]);
  const entry = { local_id: "u1", sport: "run", date: "2026-12-07", focus_origin: "set", session_focus: "long", key_session: false };
  const form = plannedFocusForm(entry, "2026-12-07");
  const fieldset = form.children.find((child) => child.tag === "fieldset");
  const radios = fieldset.descendants().filter((node) => node.tag === "input");
  assert.deepEqual(plain(radios.map((radio) => [radio.value, radio.checked])), [["auto", false], ["yes", false], ["no", true]]);
  assert.equal(textOf(fieldset.children[0]), "Schlüsseleinheit");
  // The fake does not model the selected option: the select holds the stored focus, as a browser's does.
  form.children[0].children.find((child) => child.tag === "select").value = "long";
  const choose = async (value) => {
    radios.forEach((radio) => { radio.checked = radio.value === value; });
    await fieldset.listeners.change();
  };
  await choose("yes");
  await choose("auto");
  assert.deepEqual(plain(calls), [
    ["/api/planned-units/u1/focus", { session_focus: "long", strength_intensity: null, key_session: true }],
    ["/api/planned-units/u1/focus", { session_focus: "long", strength_intensity: null, key_session: null }],
  ]);
  assert.equal(entry.key_session, null);
  // A failed save puts the choice back and names the error; the focus select alone sends no key_session.
  fail = true;
  await choose("no");
  assert.deepEqual(radios.map((radio) => radio.checked), [true, false, false]);
  assert.equal(textOf(form.children.at(-1)), "Nicht gespeichert");
  fail = false;
  calls.length = 0;
  await form.children[0].children.find((child) => child.tag === "select").listeners.change();
  assert.equal("key_session" in calls[0][1], false);
  // A strength unit has no key session.
  const strength = plannedFocusForm({ local_id: "u2", sport: "strength", date: "2026-12-08" }, "2026-12-08");
  assert.equal(strength.children.some((child) => child.tag === "fieldset"), false);
});
