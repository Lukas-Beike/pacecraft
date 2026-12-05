const assert = require("node:assert/strict");
const { test } = require("node:test");
const vm = require("node:vm");
const { extractFunctions, FakeElement, fakeDocument, textOf } = require("./frontend-harness.cjs");

// The workout text as rows and back, and the loads of a strength row (#3950, #3951).
const NAMES = ["UNIT_STEP", "UNIT_REPEAT", "unitParsedLine", "unitStepRows", "unitRowHead", "unitStepsText", "unitRowMinutes", "unitStepsMinutes", "unitExerciseRow", "unitExercises"];
const editor = () => extractFunctions("unit-editor.js", NAMES);

test("a Coach layout with labels and a repeat becomes rows and keeps its minutes", () => {
  const { unitStepRows, unitStepsMinutes, unitStepsText } = editor();
  const text = "Warmup\n- 15m 60%\n\nMain set 2x\n- 15m 90%\n- 6m 55%\n\nCooldown\n- 10m Z1 HR";
  const rows = unitStepRows(text);
  assert.equal(unitStepsMinutes(rows), 15 + 2 * (15 + 6) + 10);
  assert.equal(unitStepsText(rows), text);
});

test("text the rows cannot show stays text", () => {
  const { unitStepRows } = editor();
  for (const text of ["- 30s 120%", "- 5m 105% 90rpm", "Lockerer Dauerlauf, Puls unten halten", "Main 3x\nHinweis"]) {
    assert.equal(unitStepRows(text), null, text);
  }
  assert.deepEqual([...unitStepRows("")], []);
});

test("an exercise keeps the load its row does not edit and clears only what the athlete changed", () => {
  const { unitExerciseRow, unitExercises } = editor();
  const both = unitExerciseRow({ name: "Kniebeuge", sets: 3, reps: 8, kg: 60, rpe: 8 });
  assert.deepEqual({ ...unitExercises([both])[0] }, { ...both.base, kg: 60, rpe: 8 });

  both.amount = "65";
  assert.deepEqual([unitExercises([both])[0].kg, unitExercises([both])[0].rpe], [65, 8]);

  both.load = "pct_1rm";
  both.amount = "80";
  const changed = unitExercises([both])[0];
  assert.deepEqual([changed.kg, changed.pct_1rm, changed.rpe], [null, 80, null]);
});

// #4453: a row counts reps or seconds and keeps both values for a switch back; a hold drops a stored warm-up.
test("an exercise switches between reps and seconds and a hold drops its warm-up", () => {
  const { unitExerciseRow, unitExercises } = editor();
  const row = unitExerciseRow({ name: "Split Squat", sets: 3, reps: 8, per_side: true, warmup: { sets: 1, reps: 10, kg: null } });
  assert.deepEqual([row.timed, row.reps, row.seconds], [false, 8, 30]);
  row.timed = true;
  row.seconds = 40;
  const hold = unitExercises([row])[0];
  assert.deepEqual([hold.reps, hold.seconds, hold.per_side, hold.warmup], [null, 40, true, null]);
  row.timed = false;
  const reps = unitExercises([row])[0];
  assert.deepEqual([reps.reps, reps.seconds, reps.warmup], [8, null, { sets: 1, reps: 10, kg: null }]);
  assert.equal(unitExerciseRow({ name: "Plank", sets: 3, seconds: 45 }).timed, true);
});

// #4590: the control-run chip of a planned run sets or clears the local tag and keeps the unit's other tags.
const RENDER_NAMES = [...NAMES, "CONTROL_RUN_TAG", "UNIT_SPORTS", "UNIT_TARGETS", "UNIT_LOADS", "UNIT_NEW_STEP", "UNIT_EDITOR_SPORT_KEY", "unitEditor", "unitSportOf", "unitEditorFrom",
  "unitMarksControlRun", "unitIsControlRun", "unitControlTags", "unitContentFields", "unitPlacementFields", "unitEditorBody", "unitEditorTitle", "unitField", "unitChipField", "unitChips", "unitStepValue",
  "unitStepRow", "unitRowsList", "unitExerciseList", "unitDurationLabel", "renderUnitEditor"];

function openEditor({ kind = "unit", entry }) {
  const document = fakeDocument();
  const context = extractFunctions("unit-editor.js", RENDER_NAMES, {
    document,
    state: { data: { library: [], profile: {} } },
    FOCUS_OPTIONS: { run: ["easy", "long"], ride: ["easy"], strength: ["legs"] },
    FOCUS_LABELS: { easy: "Locker", long: "Lang", legs: "Beine" },
    STRENGTH_INTENSITY_LABELS: { light: "Leicht" },
    activitySportLabel: ({ type }) => type,
    timezoneDateKey: () => "2026-12-05",
  });
  vm.runInContext(`unitEditor = { ...unitEditorFrom({ kind: ${JSON.stringify(kind)}, entry: ${JSON.stringify(entry)} }), collect: false, range: null };`, context);
  const form = new FakeElement("form");
  form.closest = () => new FakeElement("dialog");
  vm.runInContext("renderUnitEditor", context)(form, () => {});
  const chip = form.descendants().find((node) => node.tag === "input" && node.type === "checkbox");
  return { context, form, chip, body: () => JSON.parse(JSON.stringify(vm.runInContext("unitEditorBody(unitEditor)", context))) };
}

const RUN = { sport: "run", name: "Mainufer-Runde", date: "2026-12-10", description: "- 30m Z2 HR", session_focus: "easy", target: "HR" };

test("a planned run offers the Kontrolllauf chip in its own field and sends tags only once it changed", () => {
  const { form, chip, body } = openEditor({ entry: { ...RUN, tags: ["Strecke A"] } });
  const field = form.descendants().find((node) => node.tag === "fieldset" && textOf(node).startsWith("Kennzeichnung"));
  assert.ok(field && chip, "the chip sits in a Kennzeichnung field");
  assert.equal(textOf(field), "KennzeichnungKontrolllauf");
  assert.equal(chip.checked, false);
  assert.equal("tags" in body(), false, "an untouched chip sends no tags");

  chip.checked = true;
  chip.fire("change");
  assert.deepEqual(body().tags, ["Strecke A", "control_run"]);
  chip.checked = false;
  chip.fire("change");
  assert.equal("tags" in body(), false, "toggled back, nothing changed");
});

test("clearing the chip of a marked run removes only its own tag", () => {
  const { chip, body } = openEditor({ entry: { ...RUN, tags: ["control_run", "Strecke A"] } });
  assert.equal(chip.checked, true);
  chip.checked = false;
  chip.fire("change");
  assert.deepEqual(body().tags, ["Strecke A"]);

  const lone = openEditor({ entry: { ...RUN, tags: ["control_run"] } });
  lone.chip.checked = false;
  lone.chip.fire("change");
  assert.deepEqual(lone.body().tags, [], "an empty list clears the tags on the server");
});

test("a marked run changed to another sport sends its tags without control_run, and back to a run sends none", () => {
  const { context, body } = openEditor({ entry: { ...RUN, tags: ["control_run", "Strecke A"] } });
  vm.runInContext('unitEditor.sport = "Ride";', context);
  assert.deepEqual(body().tags, ["Strecke A"]);
  vm.runInContext('unitEditor.sport = "Run";', context);
  assert.equal("tags" in body(), false);

  const unmarked = openEditor({ entry: { ...RUN, tags: ["Strecke A"] } });
  vm.runInContext('unitEditor.sport = "Ride";', unmarked.context);
  assert.equal("tags" in unmarked.body(), false, "an unmarked unit has nothing to drop");
});

test("only a planned run takes the chip: no ride, strength, library entry or new unit", () => {
  for (const options of [
    { entry: { ...RUN, sport: "ride", session_focus: "easy" } },
    { entry: { ...RUN, sport: "strength", strength_structure: [] } },
    { kind: "library", entry: { ...RUN, date: undefined } },
    { entry: null },
  ]) {
    const { chip, body } = openEditor(options);
    assert.equal(chip, undefined, JSON.stringify(options));
    assert.equal("tags" in body(), false);
  }
});
