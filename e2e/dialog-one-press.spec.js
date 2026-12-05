const { test, expect } = require("@playwright/test");

// #4450: every dialog's primary action takes effect on ONE real press, with the day read still running and, on a
// touch viewport, with the soft keyboard up (a field focused in a shortened viewport). Playwright's click() waits
// until a button is enabled and hid a button that swallowed early presses, so the press here is one raw tap or click
// at the button's position. The writes are answered here, so the fixture keeps its state.
test.use({ serviceWorkers: "block" });

const { expandConnections } = require("./helpers/connections");

const DAY = "2026-11-05";
const component = (name, amount, unit, kcal) => ({ kind: "database", name, amount, unit, kcal, carbs_g: 10, protein_g: 5, fat_g: 1, nutrition_basis: { kind: "database", food: { id: `bls:${name}`, name, source: "BLS 4.0" } } });
const COMPONENTS = [component("Basmatireis, gekocht", 280, "g", 364), component("Tofu natur", 150, "g", 180), component("Olivenöl", 15, "g", 125)].map((item, index) => ({ index, ...item }));
const MEAL = { id: "entry-meal", meal_date: DAY, meal_type: "lunch", logged_at: `${DAY}T12:00:00`, logged_time_known: true, description: "Reis mit Tofu", kcal: 669, carbs_g: 30, protein_g: 15, fat_g: 3, source: "manual", sync_state: "local", nutrition_basis: { kind: "composite", components: COMPONENTS } };
const FOOD = { id: "bls:tofu-gebacken", name: "Tofu gebacken", source: "BLS 4.0", basis_amount: 100, basis_unit: "g", per_100: { kcal: 160, carbs_g: 2, protein_g: 16, fat_g: 9 } };
const WRITE_ANSWER = { ok: true, entry: MEAL, change: null };

// Answers a read slowly, as on a large diary or a weak connection: a button that waits for it is pressed meanwhile.
const late = async (route, json) => { await new Promise((resolve) => { setTimeout(resolve, 1200); }); await route.fulfill({ json }); };
const slowDay = (page) => page.route("**/api/nutrition/day**", async (route) => { await new Promise((resolve) => { setTimeout(resolve, 1500); }); await route.fallback(); });
const SAVED_MEALS = { ok: true, templates: [{ id: "t1", name: "Gespeichert", description: "Haferflocken", kcal: 300, carbs_g: 40, protein_g: 10, fat_g: 8 }] };
const LOOKUP = { ok: true, foods: [FOOD], local: false };

// The shown diary day is the mocked meal; its components and the lookup answer from here.
async function mockMeal(page) {
  await page.route("**/api/nutrition/day**", (route) => route.fulfill({ json: { ok: true, date: DAY, entry_count: 1, entries: [MEAL], total_kcal: 669, total_carbs_g: 30, total_protein_g: 15, total_fat_g: 3 } }));
  await page.route("**/api/nutrition/products**", (route) => route.fulfill({ json: { ok: true, products: [] } }));
  await page.route("**/api/nutrition/entry/components?**", (route) => route.fulfill({ json: { ok: true, id: MEAL.id, revision: "rev-1", components: COMPONENTS } }));
  await page.route("**/api/nutrition/products/lookup", (route) => late(route, LOOKUP));
}

async function openMealEdit(page) {
  await mockMeal(page);
  await page.goto("/#nutrition/diary");
  await page.locator("#nutritionEntries .nutrition-card").getByRole("button", { name: "Mahlzeit bearbeiten: Reis mit Tofu" }).click();
  const dialog = page.locator("#nutritionMealEditDialog");
  await expect(dialog).toBeVisible();
  return dialog;
}

async function searchFirst(dialog, query) {
  await dialog.getByLabel("Datenbank durchsuchen").fill(query);
  await dialog.getByRole("button", { name: "Suchen" }).click();
  await dialog.locator(".swap-result").first().click();
}

// The saved meals of the products tab, answered here; opens the dialog of the named button of the first card.
async function openSavedMeals(page, button) {
  await page.route("**/api/nutrition/templates", (route) => (route.request().method() === "GET"
    ? late(route, SAVED_MEALS)
    : route.fallback()));
  await page.goto("/#nutrition/products");
  const section = page.locator("#nutritionTemplates details");
  await expect(section).toBeVisible();
  if (!(await section.evaluate((node) => node.open))) await section.locator("summary").click();
  await section.getByRole("button", { name: button }).first().click();
  return page.locator("#nutritionTemplateDialog");
}

// Each case: where its write goes, how the dialog opens and is filled, and the button that saves.
// `field` is the input that holds the focus (the keyboard) while the button is pressed.
const CASES = [
  {
    name: "product dialog: Ins Tagebuch eintragen (a product from the search or the list)",
    write: ["POST", /\/api\/nutrition\/entry$/], slowDay: true,
    async open(page) {
      await page.goto("/#nutrition/products");
      await expect(page.locator("#appShell")).toBeVisible();
      await page.evaluate(() => { void useNutritionProduct({ id: "one-press", name: "Einmal-Produkt", basis_amount: 100, basis_unit: "g", kcal: 60 }); });
      const dialog = page.locator("#nutritionProductUseDialog");
      await expect(dialog).toBeVisible();
      await dialog.getByLabel("Menge").fill("0.25");
      return { field: dialog.getByLabel("Menge"), button: dialog.locator("#nutritionProductUseAdd") };
    },
  },
  {
    name: "+ Mahlzeit: a searched food",
    write: ["POST", /\/api\/nutrition\/entry$/],
    async open(page) {
      await page.route("**/api/nutrition/products/lookup", (route) => late(route, LOOKUP));
      await page.route("**/api/nutrition/templates", (route) => late(route, SAVED_MEALS));
      await page.goto("/#nutrition/diary");
      await page.getByRole("button", { name: "+ Mahlzeit", exact: true }).click();
      const dialog = page.locator("#nutritionTemplateDialog");
      await dialog.getByLabel("Produkt oder Lebensmittel").fill("Tofu");
      await dialog.getByRole("button", { name: "Suchen" }).click();
      await dialog.locator(".swap-result").first().click();
      const field = dialog.getByLabel("Menge Tofu gebacken");
      await field.fill("150");
      return { field, button: dialog.getByRole("button", { name: "Eintragen" }) };
    },
  },
  {
    name: "+ Mahlzeit: a saved meal",
    write: ["POST", /\/api\/nutrition\/templates\/log$/],
    async open(page) {
      await page.route("**/api/nutrition/templates", (route) => late(route, SAVED_MEALS));
      await page.goto("/#nutrition/diary");
      await page.getByRole("button", { name: "+ Mahlzeit", exact: true }).click();
      const dialog = page.locator("#nutritionTemplateDialog");
      return { button: dialog.getByRole("button", { name: "Gespeichert" }) };
    },
  },
  {
    name: "meal edit: change the amount",
    write: ["POST", /\/api\/nutrition\/entry\/components$/],
    async open(page) {
      const dialog = await openMealEdit(page);
      const field = dialog.locator(".edit-row").nth(0).getByRole("spinbutton");
      await field.fill("300");
      return { field, button: dialog.locator("#nutritionMealEditSave") };
    },
  },
  {
    name: "meal edit: swap a component",
    write: ["POST", /\/api\/nutrition\/entry\/components$/],
    async open(page) {
      const dialog = await openMealEdit(page);
      await dialog.locator(".edit-row").nth(1).getByRole("button", { name: "Tofu natur tauschen" }).click();
      await searchFirst(dialog, "Tofu");
      return { button: dialog.locator("#nutritionMealEditSave") };
    },
  },
  {
    name: "meal edit: add a component",
    write: ["POST", /\/api\/nutrition\/entry\/components$/],
    async open(page) {
      const dialog = await openMealEdit(page);
      await dialog.getByRole("button", { name: "+ Zutat" }).click();
      await searchFirst(dialog, "Tofu");
      const field = dialog.locator(".edit-row").nth(3).getByRole("spinbutton");
      await field.fill("120");
      return { field, button: dialog.locator("#nutritionMealEditSave") };
    },
  },
  {
    name: "meal edit: remove a component",
    write: ["POST", /\/api\/nutrition\/entry\/components$/],
    async open(page) {
      const dialog = await openMealEdit(page);
      await dialog.locator(".edit-row").nth(2).getByRole("button", { name: "Olivenöl entfernen" }).click();
      return { button: dialog.locator("#nutritionMealEditSave") };
    },
  },
  {
    name: "weight dialog: Speichern",
    write: ["PUT", /\/api\/body\/weight$/],
    async open(page) {
      await page.goto("/#nutrition/body");
      await page.getByRole("button", { name: "Gewicht eintragen" }).first().click();
      const field = page.locator("#weightDialogKg");
      await field.fill("77.7");
      return { field, button: page.locator("#weightDialogSave") };
    },
  },
  {
    name: "check-in: Speichern",
    write: ["POST", /\/api\/checkins$/],
    async open(page) {
      await page.goto("/#plan/checkin");
      const dialog = page.locator("#checkinDialog");
      const field = dialog.getByLabel("Stress (0–10)");
      await field.fill("6");
      return { field, button: dialog.getByRole("button", { name: "Speichern" }) };
    },
  },
  {
    name: "body fat dialog: Speichern",
    write: ["PUT", /\/api\/body\/body-fat$/],
    async open(page) {
      await page.goto("/#nutrition/body");
      await page.getByRole("button", { name: "Körperfett eintragen" }).first().click();
      const field = page.locator("#bodyFatDialogPct");
      await field.fill("23.7");
      return { field, button: page.locator("#bodyFatDialogSave") };
    },
  },
  {
    name: "competition dialog: Speichern",
    write: ["PUT", /\/api\/competitions$/],
    async open(page) {
      await page.goto("/#plan/season");
      await page.locator("#competitionAdd").click();
      const dialog = page.locator("#competitionDialog");
      const field = dialog.getByLabel("Name");
      await field.fill("Einmal-Rennen");
      await dialog.getByLabel("Datum").fill(new Date(Date.now() + 40 * 86_400_000).toISOString().slice(0, 10));
      return { field, button: dialog.getByRole("button", { name: "Speichern" }) };
    },
  },
  {
    name: "energy goal dialog: Speichern",
    write: ["PUT", /\/api\/profile$/],
    async open(page) {
      await page.goto("/#nutrition/diary");
      await page.locator("#nutritionEnergy [data-energy-goal]").getByRole("button", { name: "Ziel festlegen" }).click();
      const dialog = page.locator("#energyGoalDialog");
      await dialog.getByText("Abnehmen").click();
      const field = dialog.getByLabel("Defizit pro Tag (kcal)");
      await field.fill("500");
      return { field, button: dialog.getByRole("button", { name: "Speichern" }) };
    },
  },
  {
    name: "saved meal: Eintragen",
    write: ["POST", /\/api\/nutrition\/templates\/log$/],
    async open(page) {
      const dialog = await openSavedMeals(page, "Eintragen");
      const field = dialog.getByLabel("Portionen");
      await field.fill("2");
      return { field, button: dialog.getByRole("button", { name: "Eintragen" }) };
    },
  },
  {
    name: "saved meal: Speichern (name and description)",
    write: ["POST", /\/api\/nutrition\/templates$/],
    async open(page) {
      const dialog = await openSavedMeals(page, "Gespeicherte Mahlzeit bearbeiten: Gespeichert");
      const field = dialog.getByLabel("Name");
      await field.fill("Gespeichert 2");
      return { field, button: dialog.getByRole("button", { name: "Speichern" }) };
    },
  },
  {
    name: "connection credentials: Speichern",
    write: ["PUT", /\/api\/settings\/credentials$/],
    async open(page) {
      await page.goto("/#more/connections");
      await expect(page.locator("#appShell")).toBeVisible();
      // The OpenAI card is the Coach's and hidden with the Coach off; Intervals.icu has the same form without the app password.
      await expandConnections(page, ["intervals"]);
      const field = page.locator("#cred-intervals_api_key");
      await field.fill("fixture-key");
      return { field, button: page.locator("#cred-submit-intervals") };
    },
  },
  {
    name: "profile: Profil speichern",
    write: ["PUT", /\/api\/profile$/],
    async open(page) {
      await page.goto("/#more/profile");
      await page.locator("#profileForm > details.profile-section").first().locator(":scope > summary").click();
      const field = page.locator("#profileForm").getByLabel("Name", { exact: true });
      await field.fill("Einmal-Athlet");
      return { field, button: page.getByRole("button", { name: "Profil speichern", exact: true }) };
    },
  },
  {
    name: "unit editor: Speichern",
    write: ["POST", /\/api\/library$/],
    async open(page) {
      await page.goto("/#plan/library");
      await page.waitForFunction(() => state.initialStateLoaded);
      await page.locator("#library").getByRole("button", { name: "+ Einheit" }).click();
      const dialog = page.locator("#unitEditDialog");
      const field = dialog.getByLabel("Name", { exact: true });
      await field.fill("Einmal-Einheit");
      await dialog.getByRole("button", { name: "+ Schritt" }).click();
      return { field, button: dialog.locator("button[type=submit]") };
    },
  },
];

// One raw press at the button's centre; no wait for it to become enabled.
async function pressOnce(page, button, touch) {
  await button.scrollIntoViewIfNeeded();
  const box = await button.boundingBox();
  const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
  if (touch) await page.touchscreen.tap(x, y);
  else await page.mouse.click(x, y);
}

for (const item of CASES) {
  for (const keyboard of [false, true]) {
    test(`@responsive one press saves: ${item.name}${keyboard ? ", keyboard up" : ""}`, async ({ page }, testInfo) => {
      test.skip(keyboard && !testInfo.project.use.hasTouch, "the keyboard variant is a touch viewport case");
      const writes = [];
      await page.route(item.write[1], (route) => {
        if (route.request().method() !== item.write[0]) return route.fallback();
        writes.push(route.request().url());
        return route.fulfill({ json: WRITE_ANSWER });
      });
      if (item.slowDay) await slowDay(page);
      const { field, button } = await item.open(page);
      if (keyboard) {
        // The keyboard takes the lower part of the screen; the field being typed in keeps the focus.
        await page.setViewportSize({ width: testInfo.project.use.viewport.width, height: 380 });
        await field?.focus();
      }
      await pressOnce(page, button, Boolean(testInfo.project.use.hasTouch));
      await expect.poll(() => writes.length).toBe(1);
      await page.waitForTimeout(300);
      expect(writes).toHaveLength(1);
    });
  }
}

// A save the browser refuses says why: the field takes focus and the dialog's status line names the problem.
test("@responsive a refused save focuses the field and keeps its message in the dialog", async ({ page }, testInfo) => {
  await page.goto("/#nutrition/body");
  await page.getByRole("button", { name: "Gewicht eintragen" }).first().click();
  const field = page.locator("#weightDialogKg");
  await field.fill("");
  await page.locator("#weightDialogSave").focus();
  await pressOnce(page, page.locator("#weightDialogSave"), Boolean(testInfo.project.use.hasTouch));
  await expect(field).toBeFocused();
  await expect(page.locator("#weightDialogStatus")).toContainText("Gewicht (kg)");
  await field.fill("77.7");
  await expect(page.locator("#weightDialogStatus")).toHaveText("");
});

test("@responsive a hidden invalid field opens its row and still names the problem", async ({ page }, testInfo) => {
  await page.goto("/#plan/checkin");
  const dialog = page.locator("#checkinDialog");
  await expect(dialog).toBeVisible();
  // A required field inside the collapsed row blocks the save; the row opens and the status line names it.
  await dialog.evaluate((node) => {
    const row = node.querySelector("details") || node.querySelector("form").appendChild(Object.assign(document.createElement("details"), { innerHTML: "<summary>Mehr</summary>" }));
    row.open = false;
    const input = Object.assign(document.createElement("input"), { required: true, type: "number", ariaLabel: "Pflichtwert" });
    // Inside a fieldset, which matches :invalid before its control does.
    const fieldset = document.createElement("fieldset");
    fieldset.append(input);
    row.append(fieldset);
  });
  await pressOnce(page, dialog.getByRole("button", { name: "Speichern" }), Boolean(testInfo.project.use.hasTouch));
  await expect(dialog.locator("details").first()).toHaveJSProperty("open", true);
  await expect(dialog.locator("output.tab-sync-detail")).toContainText("Pflichtwert");
});

// A form outside a dialog, such as the zone form of Mehr › Profil (its fields sit elsewhere, tied by form=""), has no
// status line: the refusal gets one beside the save button.
test("@responsive a refused save outside a dialog names the field beside its button", async ({ page }, testInfo) => {
  await page.goto("/#more/profile");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.evaluate(() => {
    const host = document.createElement("section");
    host.id = "oneFormHost";
    host.innerHTML = '<input id="oneFormField" form="oneForm" aria-label="Zonenobergrenzen" required><div id="oneFormActions"><button id="oneFormSave" form="oneForm" type="submit">Lokal speichern</button></div><form id="oneForm"></form>';
    document.querySelector("main").prepend(host);
    document.querySelector("#oneForm").addEventListener("submit", (event) => event.preventDefault());
  });
  await pressOnce(page, page.locator("#oneFormSave"), Boolean(testInfo.project.use.hasTouch));
  await expect(page.locator("#oneFormField")).toBeFocused();
  await expect(page.locator("#oneFormActions + output")).toContainText("Zonenobergrenzen");
  await page.locator("#oneFormField").fill("55");
  await expect(page.locator("#oneFormActions + output")).toHaveText("");
});

// The press does not take the focus off the field, so the keyboard stays and nothing moves before the click.
test("@responsive pressing a dialog's save keeps the focus in the field on a touch screen", async ({ page }, testInfo) => {
  test.skip(!testInfo.project.use.hasTouch, "the focus rule is a touch screen rule");
  await page.goto("/#nutrition/body");
  await page.getByRole("button", { name: "Gewicht eintragen" }).first().click();
  await page.locator("#weightDialogKg").fill("77.7");
  const kept = await page.evaluate(() => {
    const event = new MouseEvent("mousedown", { bubbles: true, cancelable: true });
    return document.querySelector("#weightDialogKg").focus(), !document.querySelector("#weightDialogSave").dispatchEvent(event);
  });
  expect(kept).toBe(true);
  await expect(page.locator("#weightDialogKg")).toBeFocused();
});

// Keyboard and assistive activation stay intact next to the touch rule: Enter in the field, Enter or Space on the
// focused button, and a click without a pointer (a screen reader's activation) each send exactly one write.
for (const [name, activate] of [
  ["Enter in the amount field", (field) => field.press("Enter")],
  ["Enter on the focused button", (field, button) => button.focus().then(() => button.press("Enter"))],
  ["Space on the focused button", (field, button) => button.focus().then(() => button.press("Space"))],
  ["a click without a pointer", (field, button) => button.dispatchEvent("click")],
]) {
  test(`@responsive the product dialog saves once with ${name}`, async ({ page }) => {
    const writes = [];
    await page.route(/\/api\/nutrition\/entry$/, (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      writes.push(route.request().url());
      return route.fulfill({ json: WRITE_ANSWER });
    });
    const { field, button } = await CASES[0].open(page);
    await activate(field, button);
    await expect.poll(() => writes.length).toBe(1);
    await page.waitForTimeout(300);
    expect(writes).toHaveLength(1);
  });
}

// Two refused saves before any typing: typing clears every refusal line, none stays stuck on a valid field.
test("@responsive typing clears the refusals of two forms", async ({ page }, testInfo) => {
  await page.goto("/#more/profile");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.evaluate(() => {
    const host = document.createElement("section");
    host.innerHTML = [1, 2].map((n) => `<input id="twoField${n}" form="twoForm${n}" aria-label="Feld ${n}" required><div id="twoActions${n}"><button id="twoSave${n}" form="twoForm${n}" type="submit">Speichern</button></div><form id="twoForm${n}"></form>`).join("");
    document.querySelector("main").prepend(host);
    for (const form of host.querySelectorAll("form")) form.addEventListener("submit", (event) => event.preventDefault());
  });
  const touch = Boolean(testInfo.project.use.hasTouch);
  await pressOnce(page, page.locator("#twoSave1"), touch);
  await pressOnce(page, page.locator("#twoSave2"), touch);
  await expect(page.locator("#twoActions1 + output")).toContainText("Feld 1");
  await expect(page.locator("#twoActions2 + output")).toContainText("Feld 2");
  await page.locator("#twoField1").fill("1");
  await expect(page.locator("#twoActions1 + output")).toHaveText("");
  await expect(page.locator("#twoActions2 + output")).toHaveText("");
});
