const { test, expect } = require("./helpers/today");

// A failing group read is routed (#4993): the worker would pass it on (#3842).
test.use({ serviceWorkers: "block" });

// Draft meals of a meal plan (#4932): between the eaten meals by time, outside the totals, "Gegessen" takes one over.
const meal = (day, id, time, description, kcal, planned) => ({
  id, meal_date: day, meal_type: "lunch", logged_at: `${day}T${time}:00`, logged_time_known: true, description, kcal,
  carbs_g: 50, protein_g: 20, fat_g: 10, source: "coach", sync_state: "local", nutrition_basis: { kind: "manual" }, planned,
});

test("@responsive a draft meal stands between the eaten meals and Gegessen takes it over", async ({ page }) => {
  let confirmed = null;
  let eaten = false;
  await page.route("**/api/nutrition/day**", async (route) => {
    const day = new URL(route.request().url()).searchParams.get("date") || await page.evaluate(() => timezoneDateKey(state.data?.profile?.timezone, new Date()));
    const breakfast = meal(day, "e1", "07:30", "Haferflocken", 520, false);
    const lunch = meal(day, "d1", "12:30", "Reis mit Hähnchen", 690, !eaten);
    const dinner = meal(day, "d2", "19:00", "Nudeln", 780, true);
    const entries = eaten ? [breakfast, lunch] : [breakfast];
    const total = entries.reduce((sum, item) => sum + item.kcal, 0);
    return route.fulfill({ json: {
      ok: true, date: day, entry_count: entries.length, entries, drafts: eaten ? [dinner] : [lunch, dinner],
      total_kcal: total, total_carbs_g: 50 * entries.length, total_protein_g: 20 * entries.length, total_fat_g: 10 * entries.length,
    } });
  });
  await page.route("**/api/nutrition/entry/confirm", (route) => {
    confirmed = route.request().postDataJSON();
    eaten = true;
    return route.fulfill({ json: { ok: true, entry: {}, change: { id: "change-1", entity_type: "nutrition_entry", action: "update", after_hash: "h" } } });
  });

  await page.goto("/#nutrition/diary");
  const cards = page.locator("#nutritionEntries .nutrition-card");
  await expect(cards).toHaveCount(3);
  await expect(cards.nth(0)).toContainText("Haferflocken");
  await expect(cards.nth(1)).toContainText("Entwurf");
  await expect(cards.nth(1)).toContainText("Reis mit Hähnchen");
  await expect(page.locator("#nutritionTotals .nutrition-draft-total")).toHaveText("Geplant: + 1.470 kcal");

  // The draft card keeps its text and "Gegessen" inside the screen at 200 % text size.
  const overflow = await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const width = document.documentElement.clientWidth;
    return [...document.querySelectorAll("#nutritionEntries .nutrition-draft, #nutritionEntries .nutrition-draft *")]
      .filter((element) => element.getClientRects().length && !(element instanceof SVGElement))
      .filter((element) => element.getBoundingClientRect().right > width + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
  });
  expect(overflow).toEqual([]);
  await page.evaluate(() => { document.documentElement.style.fontSize = ""; });

  await cards.nth(1).getByRole("button", { name: "Gegessen" }).click();
  // The click returns before the route handler has run: wait for the request, not for the click.
  await expect.poll(() => confirmed).toEqual({ id: "d1" });
  await expect(page.locator("#nutritionStatus")).toContainText("Als gegessen erfasst.");
  await expect(page.locator("#nutritionEntries .nutrition-draft")).toHaveCount(1);
  await expect(page.locator("#nutritionTotals .nutrition-draft-total")).toHaveText("Geplant: + 780 kcal");
});

// #5032: today's draft past its time without "Gegessen" is greyed "nicht übernommen" and counts nowhere; the
// tiles name the whole day's target and the distance to it.
test("@responsive a past draft of today counts nowhere and the tiles name the whole-day target", async ({ page }) => {
  await page.route("**/api/nutrition/day**", async (route) => {
    const day = new URL(route.request().url()).searchParams.get("date") || await page.evaluate(() => timezoneDateKey(state.data?.profile?.timezone, new Date()));
    const breakfast = meal(day, "e1", "07:30", "Brötchen von Hand", 2000, false);
    const past = { ...meal(day, "d0", "08:00", "Müsli laut Plan", 700, true), missed: true };
    const ahead = { ...meal(day, "d1", "23:30", "Nudeln laut Plan", 900, true), missed: false };
    return route.fulfill({ json: {
      ok: true, date: day, entry_count: 1, entries: [breakfast], drafts: [past, ahead],
      total_kcal: 2000, total_carbs_g: 50, total_protein_g: 20, total_fat_g: 10,
      plan: {
        against_targets: {
          kcal: { value: 2900, target: 3758, difference: -858 },
          carbs_g: { value: 300, target: [420, 700], status: "below", by: 120 },
          fat_g: { value: 100, target: [60, 90], status: "above", by: 10 },
        },
        protein_target: { value: 140, target: 140, difference: 0 },
        // #4997: energy availability and the planned deficit stand in the same grid, six tiles.
        energy_availability: { kcal_per_kg_ffm: 38, training_kcal_estimate: 600, status: "below_45" },
        planned_deficit: { kcal: 300, protected: false },
        // #5060: the evening before a long or hard session, one line under the tiles.
        evening_carbs: { carbs_g: 84, min_g: 107, reason: "hard", session: "Schwellenlauf mit sehr langem Namen im Kalender" },
      },
    } });
  });
  await page.goto("/#nutrition/diary");
  const missed = page.locator("#nutritionEntries .nutrition-draft-missed");
  await expect(missed).toHaveCount(1);
  await expect(missed).toContainText("Müsli laut Plan");
  await expect(missed).toContainText("nicht übernommen");
  // #5085: "Tag mit Plan" stands closed, its head carries the plan; no line "Geplant" repeats it.
  await expect(page.locator("#nutritionTotals .nutrition-draft-total")).toHaveCount(0);
  const fold = page.locator('#nutritionPlan details[data-fold="plan"]');
  await expect(fold).not.toHaveAttribute("open");
  await expect(fold.locator("summary")).toHaveText("Tag mit Plannoch 858 kcal");
  await fold.locator("summary").click();
  const tiles = page.locator("#nutritionPlan .nutrition-plan-tile");
  await expect(tiles).toHaveCount(6);
  await expect(tiles.nth(0)).toContainText("Ziel ganzer Tag 3.758 kcal · noch 858 kcal");
  await expect(tiles.nth(1)).toContainText("Ziel ganzer Tag 420–700 g · noch 120 g");
  await expect(tiles.nth(2)).toContainText("Ziel ganzer Tag 140 g · erreicht");
  await expect(tiles.nth(3)).toContainText("Ziel ganzer Tag 60–90 g · 10 g darüber");
  await expect(tiles.nth(4)).toContainText("Energieverfügbarkeit");
  await expect(tiles.nth(4)).toContainText("38 kcal/kg");
  await expect(tiles.nth(4)).toContainText("geplant · unter 45 · Training geschätzt");
  // The deficit the plan yields: the target's 300 and the 858 it leaves of the target.
  await expect(tiles.nth(5)).toContainText("Defizit mit Plan");
  await expect(tiles.nth(5)).toContainText("1.158 kcal");
  await expect(tiles.nth(5)).toContainText("Ziel 300 kcal · kein geschützter Tag");
  await expect(page.locator("#nutritionPlan .nutrition-plan-evening")).toHaveText("Abend vor Schwellenlauf mit sehr langem Namen im Kalender: Abendessen ≥ 107 g KH · geplant 84 g");
  // The tiles keep their words inside the screen at 200 % text size.
  const overflow = await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const width = document.documentElement.clientWidth;
    const found = [...document.querySelectorAll("#nutritionPlan *, #nutritionGroups, #nutritionGroups *, #nutritionEntries .nutrition-draft-missed *")]
      .filter((element) => element.getClientRects().length && !(element instanceof SVGElement))
      .filter((element) => element.getBoundingClientRect().right > width + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
    document.documentElement.style.fontSize = "";
    return found;
  });
  expect(overflow).toEqual([]);
});

// #4993: "Tag mit Plan" lists the weekly food-group floors below its tiles from a lazy read after the day is drawn
// (the day's own read has none); a draft with a never-eaten food says "neu"; "Als Mahlzeit speichern" opens the
// composer with the draft's foods and amounts and saves it as a meal.
// A slow group read of one day never draws on the day shown after it (the guard in renderNutritionPlanGroups).
test("@responsive a delayed group read of today is dropped once tomorrow is shown", async ({ page }) => {
  let releaseToday;
  const todayHeld = new Promise((resolve) => { releaseToday = resolve; });
  const groups = (known) => ({
    ok: true, from: "2026-12-12", to: "2026-12-18",
    floors: { vegetables_fruit: { floor_g: 3850, known_g: known, status: "open" } },
    unknown: { entries: 0, kcal: 0 }, new_foods: {},
  });
  await page.route("**/api/nutrition/day**", async (route) => {
    const day = new URL(route.request().url()).searchParams.get("date") || await page.evaluate(() => timezoneDateKey(state.data?.profile?.timezone, new Date()));
    return route.fulfill({ json: {
      ok: true, date: day, entry_count: 0, entries: [], drafts: [meal(day, "d1", "23:30", "Reis", 400, true)],
      total_kcal: null, total_carbs_g: null, total_protein_g: null, total_fat_g: null,
      plan: { against_targets: { kcal: { value: 400, target: 2700 } }, protein_target: { value: 10, target: 140 } },
    } });
  });
  await page.route("**/api/nutrition/plan/groups**", async (route) => {
    const day = new URL(route.request().url()).searchParams.get("date");
    if (day === await page.evaluate(() => todayIso())) {
      await todayHeld;
      return route.fulfill({ json: groups(1111) });
    }
    return route.fulfill({ json: groups(2222) });
  });
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#nutritionPlan .nutrition-plan-tile")).toHaveCount(4);
  await page.locator("#nutritionNext").click();
  const list = page.locator("#nutritionGroups .grp-list");
  await expect(list).toContainText("2.222 von 3.850 g");
  releaseToday();
  // Today's answer arrives after the switch and is dropped: tomorrow keeps its one list.
  await page.waitForTimeout(500);
  await expect(list).toHaveCount(1);
  await expect(list).not.toContainText("1.111");
});

test("@responsive the plan lists the weekly food groups, marks new dishes and saves a draft as a meal", async ({ page }) => {
  const groupReads = [];
  const saved = [];
  let groupsFail = false;
  await page.route("**/api/nutrition/day**", async (route) => {
    const day = new URL(route.request().url()).searchParams.get("date") || await page.evaluate(() => timezoneDateKey(state.data?.profile?.timezone, new Date()));
    const planned = day === await page.evaluate(() => todayIso());
    const drafts = planned ? [meal(day, "d1", "23:30", "Quark mit Linsen", 640, true), meal(day, "d2", "23:45", "Reis", 400, true)] : [];
    return route.fulfill({ json: {
      ok: true, date: day, entry_count: 0, entries: [], drafts, total_kcal: null, total_carbs_g: null, total_protein_g: null, total_fat_g: null,
      plan: planned ? {
        against_targets: { kcal: { value: 1040, target: 2700 }, carbs_g: { value: 100, target: [420, 700], status: "below", by: 320 }, fat_g: { value: 20, target: [60, 90], status: "below", by: 40 } },
        protein_target: { value: 40, target: 140 },
      } : null,
    } });
  });
  await page.route("**/api/nutrition/plan/groups**", async (route) => {
    groupReads.push(new URL(route.request().url()).searchParams.get("date"));
    if (groupsFail) return route.fulfill({ status: 503, json: { ok: false, error: "weg" } });
    return route.fulfill({ json: {
      ok: true, from: "2026-12-12", to: "2026-12-18",
      floors: {
        vegetables_fruit: { floor_g: 3850, known_g: 1250, status: "open" },
        nuts_seeds: { floor_g: 175, known_g: 0, status: "open" },
        plant_oil: { floor_g: 70, known_g: 90, status: "reached" },
        legumes: { floor_g: 125, known_g: 125, status: "reached" },
        fish: { floor_g: 120, known_g: 60, status: "open" },
      },
      fat_sources: { g: 130, share_of_fat_pct: 62 }, unknown: { entries: 2, kcal: 800 }, new_foods: { d1: ["Linsen"] },
      saturated: { g: 142, known_fat_g: 486, share_of_known_fat_pct: 29, share_of_energy_pct: 12, entries_without: 3 },
    } });
  });
  await page.route("**/api/nutrition/entry/components**", (route) => route.fulfill({ json: { ok: true, id: "d1", revision: "r1", components: [
    { index: 0, kind: "local_product", name: "Quark", amount: 250, unit: "g", kcal: 160, carbs_g: 10, protein_g: 30, fat_g: 1, nutrition_basis: { kind: "local_product", product: { id: "p-quark", name: "Quark" } } },
    { index: 1, kind: "estimate", name: "Linsensoße", amount: 1, unit: "portion", kcal: 120, carbs_g: 10, protein_g: null, fat_g: 6, nutrition_basis: { kind: "estimate" } },
  ] } }));
  await page.route("**/api/nutrition/templates", async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    saved.push(route.request().postDataJSON());
    return route.fulfill({ json: { ok: true, template: { id: "t-new", name: saved.at(-1).name }, change: { id: "00000000-0000-4000-8000-000000000002", entity_type: "nutrition_template", action: "create", after_hash: "h" } } });
  });
  await page.goto("/#nutrition/diary");
  const today = await page.evaluate(() => todayIso());
  const list = page.locator("#nutritionGroups .grp-list");
  // The block stands closed above the meals until it is opened (#5069).
  const groups = page.locator("#nutritionGroups details");
  await expect(groups.locator("summary")).toHaveText("Lebensmittelgruppen");
  await expect(list).toBeHidden();
  await groups.locator("summary").click();
  await expect(list).toBeVisible();
  const rows = list.locator(".grp-row");
  await expect(rows).toHaveCount(5);
  await expect(rows.locator("span")).toHaveText(["Obst und Gemüse", "Nüsse und Samen", "Pflanzenöl", "Hülsenfrüchte", "Fisch"]);
  await expect(rows.locator("strong")).toHaveText(["1.250 von 3.850 g", "0 von 175 g", "90 von 70 g", "125 von 125 g", "60 von 120 g"]);
  // The bar fills by the known grams, capped at the floor.
  const fills = await rows.locator(".grp-bar > i").evaluateAll((bars) => bars.map((bar) => Math.round(bar.getBoundingClientRect().width / bar.parentElement.getBoundingClientRect().width * 100)));
  expect(fills).toEqual([32, 0, 100, 100, 50]);
  await expect(rows.nth(0)).toContainText("2 Einträge unbekannt");
  await expect(rows.nth(2)).not.toContainText("unbekannt");
  // The saturated fat of the labels that state it follows as its own grey line, without a share of energy (#5045).
  await expect(page.locator("#nutritionGroups .grp-fat")).toHaveText(["Fettquellen 130 g · 62 % des Fetts", "Gesättigte Fettsäuren 29 % des bekannten Fetts (142 von 486 g) · 3 Einträge ohne Angabe"]);
  // No verdict colours or words: the rows carry numbers only.
  await expect(list).not.toContainText(/zu wenig|fehlt|erreicht|Ziel/);
  // Each draw of the day asks once, for that day.
  expect(groupReads.length).toBeGreaterThan(0);
  expect(groupReads.every((day) => day === today)).toBe(true);

  // "neu" stands on the draft with the new food, named in its label; the other draft has none.
  const [dish, rice] = [page.locator(".nutrition-draft", { hasText: "Quark mit Linsen" }), page.locator(".nutrition-draft", { hasText: "Reis" })];
  await expect(dish.getByRole("img", { name: "neu: Linsen" })).toHaveText("neu");
  await expect(rice.getByRole("img")).toHaveCount(0);

  // The list and the draft's actions keep their words inside the screen at 200 % text size.
  const overflow = await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const width = document.documentElement.clientWidth;
    const found = [...document.querySelectorAll("#nutritionPlan .nutrition-plan, #nutritionPlan .nutrition-plan *, #nutritionGroups, #nutritionGroups *, #nutritionEntries .nutrition-draft, #nutritionEntries .nutrition-draft *")]
      .filter((element) => element.getClientRects().length && !(element instanceof SVGElement))
      .filter((element) => element.getBoundingClientRect().right > width + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
    document.documentElement.style.fontSize = "";
    return found;
  });
  expect(overflow).toEqual([]);

  // "Als Mahlzeit speichern" opens the composer with the name, the foods and the amounts of the draft.
  await dish.getByRole("button", { name: "Als Mahlzeit speichern" }).click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await expect(dialog.getByRole("heading", { name: "Mahlzeit zusammenstellen" })).toBeVisible();
  await expect(dialog.getByLabel("Name")).toHaveValue("Quark mit Linsen");
  await expect(dialog.getByLabel("Menge Quark")).toHaveValue("250");
  await expect(dialog.locator(".edit-row", { hasText: "Linsensoße" })).toContainText("Schätzung");
  await dialog.getByRole("button", { name: "Als Mahlzeit speichern" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionStatus")).toContainText("Mahlzeit gespeichert.");
  expect(saved).toEqual([{
    name: "Quark mit Linsen", description: "Quark, Linsensoße",
    components: [
      { kind: "local_product", product_id: "p-quark", amount: 250, unit: "g" },
      { kind: "estimate", name: "Linsensoße", amount: 1, unit: "portion", kcal: 120, carbs_g: 10, protein_g: null, fat_g: 6 },
    ],
  }]);

  // A day without drafts has no plan and asks no group read; a failing read leaves the list out without a word.
  // A late read of today (the save draws the day again) may still land; no read asks for the next day.
  await page.locator("#nutritionNext").click();
  await expect(page.locator("#nutritionEmptyDay")).toBeVisible();
  expect(groupReads.filter((day) => day !== today)).toEqual([]);
  groupsFail = true;
  // The baseline right before the click, so the read counted after it is the one the click asked for.
  const reads = groupReads.length;
  await page.locator("#nutritionToday").click();
  await expect(page.locator("#nutritionPlan .nutrition-plan-tile")).toHaveCount(4);
  await expect.poll(() => groupReads.length).toBeGreaterThan(reads);
  await expect(page.locator("#nutritionGroups .grp-list")).toHaveCount(0);
  await expect(page.locator("#nutritionStatus")).toHaveText("");
});

// #4978: "+ Entwurf" creates a draft for today to today + 7 through the real server; the day then says in
// words where Gegessenes + Entwürfe stand against the targets. "+ Mahlzeit" stays for today and the past.
test("@responsive + Entwurf plans a meal for tomorrow and the day shows its plan against the targets", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  const add = page.getByRole("button", { name: "+ Mahlzeit", exact: true });
  const draft = page.getByRole("button", { name: "+ Entwurf", exact: true });
  await expect(add).toBeVisible();
  await expect(draft).toBeVisible();
  const product = await page.evaluate(async () => (await api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ confirmed: true, name: "Entwurf Skyr", basis_amount: 100, basis_unit: "g", kcal: 60, carbs_g: 4, protein_g: 11, fat_g: 0.2 }) })).product.id);
  await page.reload();
  await page.locator("#nutritionNext").click();
  // Tomorrow has no meals to log yet, only a plan.
  await expect(add).toBeHidden();
  await expect(draft).toBeVisible();
  await draft.click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await expect(dialog.getByRole("heading", { name: "Entwurf hinzufügen" })).toBeVisible();
  await dialog.getByLabel("Abendessen").check();
  await dialog.getByLabel("Produkt oder Lebensmittel").fill("Entwurf Skyr");
  await dialog.getByRole("button", { name: "Suchen" }).click();
  await dialog.locator(".swap-result", { hasText: "Entwurf Skyr" }).first().click();
  await dialog.getByLabel("Menge Entwurf Skyr").fill("300");
  await dialog.getByRole("button", { name: "Als Entwurf eintragen" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionStatus")).toContainText("als Abendessen (Entwurf) geplant.");
  const card = page.locator(".nutrition-card.nutrition-draft", { hasText: "Entwurf Skyr" });
  await expect(card).toContainText("Entwurf");
  await expect(card).toContainText("180 kcal");
  // The plan of the day: four tiles, each with its target and a word; the seeded data (body fat, a priced
  // session) adds the energy availability tile (#4997), a "lose" goal the deficit tile.
  const tiles = page.locator("#nutritionPlan .nutrition-plan-tile");
  // The same day read through the API says which of the two extra tiles the server's plan carries.
  const { plan } = await page.evaluate(() => api(`/api/nutrition/day?date=${addDateKey(todayIso(), 1)}`));
  await expect(tiles).toHaveCount(4 + (plan.energy_availability ? 1 : 0) + (plan.planned_deficit ? 1 : 0));
  await expect(tiles.filter({ hasText: "Energieverfügbarkeit" })).toHaveCount(plan.energy_availability ? 1 : 0);
  await expect(tiles.filter({ hasText: "Defizit mit Plan" })).toHaveCount(plan.planned_deficit ? 1 : 0);
  // The evening line only the evening before a long or hard session (#5060).
  await expect(page.locator("#nutritionPlan .nutrition-plan-evening")).toHaveCount(plan.evening_carbs ? 1 : 0);
  await expect(tiles.first()).toContainText("Energie");
  await expect(tiles.nth(1)).toContainText("Kohlenhydrate");
  // The week's food groups come from the real read (#4993): five floors, and the new product's draft says "neu".
  const floors = page.locator("#nutritionGroups .grp-row");
  await expect(floors).toHaveCount(5);
  await expect(floors.first()).toContainText("unbekannt");
  await expect(card.getByRole("img", { name: "neu: Entwurf Skyr" })).toBeVisible();
  // The tiles keep their words inside the screen at 200 % text size, the closed "Tag mit Plan" opened (#5085).
  await page.locator('#nutritionPlan details[data-fold="plan"] > summary').click();
  await expect(tiles.first()).toBeVisible();
  const overflow = await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const width = document.documentElement.clientWidth;
    const found = [...document.querySelectorAll("#nutritionPlan *, #nutritionGroups, #nutritionGroups *")]
      .filter((element) => element.getClientRects().length)
      .filter((element) => element.getBoundingClientRect().right > width + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
    document.documentElement.style.fontSize = "";
    return found;
  });
  expect(overflow).toEqual([]);
  // "Als Mahlzeit speichern" opens the composer with the draft's food and amount and keeps it as a saved meal (#4993).
  await card.getByRole("button", { name: "Als Mahlzeit speichern" }).click();
  await expect(dialog.getByRole("heading", { name: "Mahlzeit zusammenstellen" })).toBeVisible();
  await expect(dialog.getByLabel("Name")).toHaveValue(/Entwurf Skyr/);
  await expect(dialog.getByLabel("Menge Entwurf Skyr")).toHaveValue("300");
  await dialog.getByLabel("Name").fill("Entwurf Skyr Vorlage");
  await dialog.getByRole("button", { name: "Als Mahlzeit speichern" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionStatus")).toContainText("Mahlzeit gespeichert.");
  // A draft is never queued: the day's totals do not count it.
  await expect(page.locator("#nutritionTotals .nutrition-total")).toHaveCount(0);
  // Today to today + 7 keep the button (#4994); eight days ahead has none.
  for (let reach = 2; reach <= 7; reach += 1) await page.locator("#nutritionNext").click();
  await expect(draft).toBeVisible();
  await page.locator("#nutritionNext").click();
  await expect(draft).toBeHidden();
  // The draft, the saved meal and the product of this test go again.
  await page.evaluate(async (id) => {
    const { drafts } = await api(`/api/nutrition/day?date=${addDateKey(todayIso(), 1)}`);
    for (const item of drafts) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id: item.id }) });
    const { templates } = await api("/api/nutrition/templates");
    for (const template of templates.filter((item) => item.name === "Entwurf Skyr Vorlage")) await api("/api/nutrition/templates/delete", { method: "POST", body: JSON.stringify({ id: template.id, confirmed: true }) });
    await api("/api/nutrition/products/archive", { method: "POST", body: JSON.stringify({ id, confirmed: true }) });
  }, product);
});

// #5003: "Auswärts essen" in the "+ Entwurf" sheet plans an estimated draft by its kcal; carbohydrate, protein
// and fat stay unknown when empty, the card says "Menge geschätzt" and the shopping list never names it.
test("@responsive an eating-out placeholder plans estimated kcal and stays off the shopping list", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.locator("#nutritionNext").click();
  await page.getByRole("button", { name: "+ Entwurf", exact: true }).click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await dialog.getByLabel("Abendessen").check();
  await dialog.getByLabel("Was").fill("Restaurant: Italiener");
  const add = dialog.getByRole("button", { name: "Auswärts eintragen" });
  // Without kcal nothing is saved.
  await add.click();
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("kcal (geschätzt)")).toBeFocused();
  await dialog.getByLabel("kcal (geschätzt)").fill("1100");
  await dialog.getByLabel("Eiweiß g").fill("45");
  // The fields keep their labels inside the sheet at 200 % text size.
  const overflow = await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const sheet = document.querySelector("#nutritionTemplateDialog form").getBoundingClientRect();
    const found = [...document.querySelectorAll(".nutrition-eat-out *")]
      .filter((element) => element.getClientRects().length)
      .filter((element) => element.getBoundingClientRect().right > sheet.right + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
    document.documentElement.style.fontSize = "";
    return found;
  });
  expect(overflow).toEqual([]);
  await add.click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator("#nutritionStatus")).toContainText("„Restaurant: Italiener“ als Abendessen (Entwurf) geplant.");
  const card = page.locator(".nutrition-card.nutrition-draft", { hasText: "Restaurant: Italiener" });
  await expect(card).toContainText("Menge geschätzt");
  await expect(card).toContainText("1.100 kcal");
  const read = await page.evaluate(async () => {
    const day = addDateKey(todayIso(), 1);
    const { drafts } = await api(`/api/nutrition/day?date=${day}`);
    const shopping = await api("/api/nutrition/shopping");
    for (const item of drafts) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id: item.id }) });
    const away = drafts.find((item) => item.description === "Restaurant: Italiener");
    return {
      values: [away.kcal, away.carbs_g, away.protein_g, away.fat_g, away.estimate_uncertain],
      listed: [...shopping.items, ...shopping.without_product].map((row) => row.name),
    };
  });
  expect(read.values).toEqual([1100, null, 45, null, true]);
  expect(read.listed).not.toContain("Restaurant: Italiener");
});

// #4933: "Einkaufsliste (n)" under the diary opens the products of the drafts of today to today + 7 with their
// totals and packages; a check holds while the total is unchanged and goes when more is planned.
test("@responsive the shopping list totals the drafts and a check goes when the total changes", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  const ids = await page.evaluate(async () => {
    const product = (await api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ confirmed: true, name: "Liste Skyr", basis_amount: 100, basis_unit: "g", kcal: 60, carbs_g: 4, protein_g: 11, fat_g: 0.2, package_amount: 450, package_unit: "g" }) })).product.id;
    const plan = (offset, amount) => api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: addDateKey(todayIso(), offset), meal_type: "snack", product_id: product, amount, unit: "g", planned: true }) });
    const drafts = [(await plan(0, 300)).entry.id, (await plan(1, 250)).entry.id];
    return { product, drafts };
  });
  await page.reload();
  const open = page.getByRole("button", { name: /^Einkaufsliste \(\d+\)$/ });
  await expect(open).toBeVisible();
  const mine = page.locator("#nutritionTemplateDialog .shop-row", { hasText: "Liste Skyr", hasNotText: "übrig" });
  await open.click();
  await expect(mine).toContainText("550 g · 2 Packungen (à 450 g)");
  await expect(mine).toContainText("aus 2 Mahlzeiten");
  const dialog = page.locator("#nutritionTemplateDialog");
  const before = Number((await open.textContent()).match(/\d+/)[0]);
  await mine.getByRole("checkbox").check();
  await expect(open).toHaveText(`Einkaufsliste (${before - 1})`);
  await expect(mine).toHaveClass(/is-done/);
  await dialog.getByRole("button", { name: "Schließen" }).click();
  // The mark is stored: a new read shows the row checked.
  await page.reload();
  await open.click();
  await expect(mine.getByRole("checkbox")).toBeChecked();
  // #5002: 2 packages of 450 g were bought for 550 g planned: 350 g are left over.
  const rest = dialog.locator(".shop-list .shop-row", { hasText: "Liste Skyr" }).filter({ hasText: "übrig" });
  await expect(dialog.getByRole("heading", { name: "Packungsreste" })).toBeVisible();
  await expect(rest).toContainText("350 g übrig");
  await dialog.getByRole("button", { name: "Schließen" }).click();
  // More planned: the row is open again with only the difference, and its remainder is gone.
  await page.evaluate((id) => api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: todayIso(), meal_type: "snack", product_id: id, amount: 100, unit: "g", planned: true }) }), ids.product);
  await page.reload();
  await open.click();
  await expect(mine).toContainText("noch 100 g · 1 Packung (à 450 g)");
  await expect(mine).toContainText("550 g gekauft, 650 g geplant");
  await expect(mine.getByRole("checkbox")).not.toBeChecked();
  await expect(dialog.getByRole("heading", { name: "Packungsreste" })).toBeHidden();
  // The sheet keeps its text inside the screen at 200 % text size, with the partly bought row and with a remainder.
  const overflowing = () => page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
    const sheet = document.querySelector("#nutritionTemplateDialog");
    const width = document.documentElement.clientWidth;
    const found = [...sheet.querySelectorAll(".shop-list, .shop-list *, .chip-field, .chip-field *")]
      .filter((element) => element.getClientRects().length)
      .filter((element) => element.getBoundingClientRect().right > width + 1 || element.scrollWidth > element.clientWidth + 1)
      .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
    document.documentElement.style.fontSize = "";
    return found;
  });
  expect(await overflowing()).toEqual([]);
  // Checked again, the bought amount is the new total: 900 g bought for 650 g planned leave 250 g.
  await mine.getByRole("checkbox").check();
  await expect(mine).not.toContainText("gekauft");
  await expect(rest).toContainText("250 g übrig");
  expect(await overflowing()).toEqual([]);
  await dialog.getByRole("button", { name: "Schließen" }).click();
  // The drafts and the product of this test go again.
  await page.evaluate(async ({ product, drafts }) => {
    const today = await api(`/api/nutrition/day?date=${todayIso()}`);
    for (const id of [...drafts, ...today.drafts.map((item) => item.id)]) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id }) }).catch(() => {});
    await api("/api/nutrition/products/archive", { method: "POST", body: JSON.stringify({ id: product, confirmed: true }) });
  }, ids);
});

// #5002: "Bis" ends the list on a day of today to today + 7 (default today + 3); the device remembers the choice
// and the count button follows it.
test("@responsive the shopping list ends on the day chosen under Bis and the device remembers it", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  const ids = await page.evaluate(async () => {
    const make = async (name) => (await api("/api/nutrition/products", { method: "POST", body: JSON.stringify({ confirmed: true, name, basis_amount: 100, basis_unit: "g", kcal: 60, carbs_g: 4, protein_g: 11, fat_g: 0.2 }) })).product.id;
    const plan = async (product, offset, amount) => (await api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: addDateKey(todayIso(), offset), meal_type: "snack", product_id: product, amount, unit: "g", planned: true }) })).entry.id;
    const near = await make("Bis Nah");
    const far = await make("Bis Fern");
    return { products: [near, far], drafts: [await plan(near, 0, 200), await plan(near, 5, 300), await plan(far, 5, 100)] };
  });
  await page.reload();
  const label = (days) => page.evaluate((n) => nutritionRaceDay(addDateKey(todayIso(), n), true), days);
  const open = page.getByRole("button", { name: /^Einkaufsliste \(\d+\)$/ });
  const dialog = page.locator("#nutritionTemplateDialog");
  const near = dialog.locator(".shop-row", { hasText: "Bis Nah" });
  const far = dialog.locator(".shop-row", { hasText: "Bis Fern" });
  await expect(open).toBeVisible();
  const before = Number((await open.textContent()).match(/\d+/)[0]);
  await open.click();
  // Default today + 3: the draft of today only, the chip of that day chosen.
  await expect(dialog.getByRole("radio", { name: await label(3) })).toBeChecked();
  await expect(dialog.locator(".tab-sync-detail", { hasText: "Entwürfe von heute bis" })).toContainText(await page.evaluate(() => nutritionPotDay(addDateKey(todayIso(), 3))));
  await expect(near).toContainText("200 g");
  await expect(far).toHaveCount(0);
  // Today + 5: both drafts of the product, and the second product.
  await dialog.locator(".chip", { hasText: await label(5) }).click();
  await expect(near).toContainText("500 g");
  await expect(far).toContainText("100 g");
  await expect(open).toHaveText(`Einkaufsliste (${before + 1})`);
  await dialog.getByRole("button", { name: "Schließen" }).click();
  // The choice stays across a reload, in the sheet and on the button.
  await page.reload();
  await expect(open).toHaveText(`Einkaufsliste (${before + 1})`);
  await open.click();
  await expect(dialog.getByRole("radio", { name: await label(5) })).toBeChecked();
  await expect(near).toContainText("500 g");
  // Back to the default; the drafts and products of this test go again.
  await dialog.locator(".chip", { hasText: await label(3) }).click();
  await expect(far).toHaveCount(0);
  await dialog.getByRole("button", { name: "Schließen" }).click();
  await page.evaluate(async ({ products, drafts }) => {
    for (const id of drafts) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id }) }).catch(() => {});
    for (const id of products) await api("/api/nutrition/products/archive", { method: "POST", body: JSON.stringify({ id, confirmed: true }) });
  }, ids);
});

// #4992: the sheets of "+ Mahlzeit" and "+ Entwurf" offer "Online suchen" below the own hits, with and without one.
// A plain search asks no database; only the tap does.
for (const [button, heading] of [["+ Mahlzeit", "Mahlzeit hinzufügen"], ["+ Entwurf", "Entwurf hinzufügen"]]) {
  test(`@responsive ${button} offers Online suchen below the own products, with or without a hit`, async ({ page }) => {
    const asked = [];
    const food = { id: "off:1", name: "Online Gouda", brand: "Violife", basis_amount: 100, basis_unit: "g", kcal: 300, carbs_g: 1, protein_g: 1, fat_g: 25, per_100: { kcal: 300, carbs_g: 1, protein_g: 1, fat_g: 25 }, source: "Open Food Facts" };
    const own = { id: "own-1", name: "Gouda Geschmack", brand: "Violife", basis_amount: 100, basis_unit: "g", kcal: 280, carbs_g: 2, protein_g: 1, fat_g: 24 };
    await page.route("**/api/nutrition/products/lookup", (route) => {
      const body = route.request().postDataJSON();
      asked.push(Boolean(body.online));
      return route.fulfill({ json: body.online ? { ok: true, foods: [food], local: false, failed_sources: [] } : { ok: true, foods: body.query === "Gouda" ? [own] : [], local: true } });
    });
    await page.goto("/#nutrition/diary");
    await page.getByRole("button", { name: button, exact: true }).click();
    const dialog = page.locator("#nutritionTemplateDialog");
    await expect(dialog.getByRole("heading", { name: heading })).toBeVisible();
    for (const [query, hit] of [["Gouda", true], ["Tofu", false]]) {
      await dialog.getByLabel("Produkt oder Lebensmittel").fill(query);
      await dialog.getByRole("button", { name: "Suchen", exact: true }).click();
      await expect(dialog.getByRole("heading", { name: "Deine Produkte" })).toBeVisible();
      await expect(dialog.locator(".swap-result", { hasText: "Gouda Geschmack" })).toHaveCount(hit ? 1 : 0);
      expect(asked).not.toContain(true);
      await dialog.getByRole("button", { name: "Online suchen" }).click();
      await expect(dialog.getByRole("heading", { name: "Online-Datenbanken" })).toBeVisible();
      await expect(dialog.locator(".swap-result", { hasText: "Online Gouda" })).toHaveCount(1);
      asked.length = 0;
    }
  });
}

// The sheet keeps its chips and buttons inside the dialog at 200 % text size.
const sheetOverflow = (page) => page.evaluate(() => {
  document.documentElement.style.fontSize = "200%";
  const sheet = document.querySelector("#nutritionTemplateDialog form").getBoundingClientRect();
  const found = [...document.querySelectorAll("#nutritionTemplateDialog form *")]
    .filter((element) => element.getClientRects().length)
    .filter((element) => element.getBoundingClientRect().right > sheet.right + 1 || element.scrollWidth > element.clientWidth + 1)
    .map((element) => `${element.tagName.toLowerCase()}.${element.className}`);
  document.documentElement.style.fontSize = "";
  return found;
});

// Eaten meals of one day, made through the API: [meal type, description, time, kcal] each; their ids come back.
const logMeals = (page, offset, meals) => page.evaluate(async ({ offset, meals }) => {
  const ids = [];
  for (const [meal_type, description, meal_time, kcal] of meals) {
    const body = { meal_date: addDateKey(todayIso(), offset), meal_type, description, meal_time, kcal };
    ids.push((await api("/api/nutrition/entry", { method: "POST", body: JSON.stringify(body) })).entry.id);
  }
  return ids;
}, { offset, meals });

// The drafts of the days from today on as [description, time], then the cleanup of what a test planned.
const draftsOf = (page, offset) => page.evaluate(async (offset) => (await api(`/api/nutrition/day?date=${addDateKey(todayIso(), offset)}`)).drafts.map((item) => [item.description, item.logged_at.slice(11, 16), item.meal_type]), offset);
const removeNutritionEntries = (page, ids, draftOffsets = []) => page.evaluate(async ({ ids, draftOffsets }) => {
  for (const offset of draftOffsets) ids.push(...(await api(`/api/nutrition/day?date=${addDateKey(todayIso(), offset)}`)).drafts.map((item) => item.id));
  for (const id of ids) await api("/api/nutrition/entry/delete", { method: "POST", body: JSON.stringify({ id }) }).catch(() => {});
}, { ids, draftOffsets });

// #5004: "Tag kopieren" on a past day copies the chosen eaten meals as drafts of a day from today to today + 3,
// each at its time and type; "Rückgängig" takes them back. Today has no such button.
test("@responsive Tag kopieren plans the chosen meals of a past day as drafts of tomorrow", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  const ids = await logMeals(page, -2, [["breakfast", "Kopie Haferflocken", "07:30", 520], ["lunch", "Kopie Reis · 1 Portion", "12:45", 690], ["snack", "Kopie Banane", "16:00", 110]]);
  await page.reload();
  await expect(page.getByRole("button", { name: "Tag kopieren", exact: true })).toBeHidden();
  for (const step of [1, 2]) await page.locator("#nutritionPrevious").click();
  const copy = page.getByRole("button", { name: "Tag kopieren", exact: true });
  await expect(copy).toBeVisible();
  await expect(page.getByRole("button", { name: "Wochenvorlagen", exact: true })).toBeHidden();
  await copy.click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await expect(dialog.getByRole("heading", { name: "Tag als Entwurf kopieren" })).toBeVisible();
  expect(await sheetOverflow(page)).toEqual([]);
  // The days are today to today + 7 and tomorrow is chosen; the meals carry their time and the name before " · ".
  await expect(dialog.locator("input[name=to]")).toHaveCount(8);
  const tomorrow = await page.evaluate(() => addDateKey(todayIso(), 1));
  await expect(dialog.locator("input[name=to]:checked")).toHaveValue(tomorrow);
  for (const box of await dialog.locator("input[name=meal]").all()) await box.uncheck();
  await dialog.getByLabel("07:30 Kopie Haferflocken").check();
  await dialog.getByLabel("12:45 Kopie Reis", { exact: true }).check();
  await dialog.getByRole("button", { name: "Kopieren", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  const status = page.locator("#nutritionStatus");
  await expect(status).toContainText("2 Mahlzeiten als Entwurf für");
  expect(await draftsOf(page, 1)).toEqual([["Kopie Haferflocken", "07:30", "breakfast"], ["Kopie Reis · 1 Portion", "12:45", "lunch"]]);
  // The copy is a draft: the day it came from and its totals stay as they were.
  await status.getByRole("button", { name: "Rückgängig" }).click();
  await expect(status).toContainText("Zurückgenommen.");
  expect(await draftsOf(page, 1)).toEqual([]);
  await removeNutritionEntries(page, ids);
});

// #5004: "Wochenvorlagen" keeps the last 7 eaten days per week type; a saved type is replaced only after the
// question, and "Ab morgen planen" makes drafts from tomorrow on, leaving a day that has drafts alone.
test("@responsive Wochenvorlagen save a week, ask before replacing it and plan it from tomorrow", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  const ids = [
    ...await logMeals(page, -7, [["breakfast", "Vorlage Müsli", "08:00", 400]]),
    ...await logMeals(page, -6, [["dinner", "Vorlage Pasta", "19:00", 800]]),
  ];
  // Tapering exists before the test, whatever an earlier run left.
  await page.evaluate(() => api("/api/nutrition/week-templates", { method: "POST", body: JSON.stringify({ kind: "taper", replace: true }) }));
  const saved = () => page.evaluate(async () => Object.fromEntries((await api("/api/nutrition/week-templates")).templates.map((item) => [item.kind, item.saved_at])));
  const before = (await saved()).taper;
  await page.reload();
  const open = page.getByRole("button", { name: "Wochenvorlagen", exact: true });
  await expect(open).toBeVisible();
  await open.click();
  const dialog = page.locator("#nutritionTemplateDialog");
  await expect(dialog.getByRole("heading", { name: "Wochenvorlagen" })).toBeVisible();
  await expect(dialog.locator(".edit-row", { hasText: "Tapering" })).toContainText(/7 Tage · \d+ Mahlzeiten · Ø [\d.]+ kcal/);
  expect(await sheetOverflow(page)).toEqual([]);
  // A saved type asks first; "Abbrechen" keeps the template as it was.
  const confirmation = page.locator("#confirmationDialog");
  await dialog.getByLabel("Tapering").check();
  await dialog.getByRole("button", { name: "Speichern", exact: true }).click();
  await expect(confirmation.getByRole("heading", { name: "Vorlage „Tapering“ ersetzen?" })).toBeVisible();
  await confirmation.getByRole("button", { name: "Abbrechen" }).click();
  await expect(dialog).toBeVisible();
  expect((await saved()).taper).toBe(before);
  await dialog.getByRole("button", { name: "Speichern", exact: true }).click();
  await confirmation.getByRole("button", { name: "Ersetzen" }).click();
  const status = page.locator("#nutritionStatus");
  await expect(status).toContainText("Vorlage „Tapering“ gespeichert.");
  // Another type saves without a question, unless an earlier run of this test left it in this fixture:
  // then it asks, as for Tapering. The template is no undoable change.
  const buildSaved = "build" in await saved();
  await open.click();
  await dialog.getByLabel("Aufbau").check();
  await dialog.getByRole("button", { name: "Speichern", exact: true }).click();
  if (buildSaved) {
    await expect(confirmation.getByRole("heading", { name: "Vorlage „Aufbau“ ersetzen?" })).toBeVisible();
    await confirmation.getByRole("button", { name: "Ersetzen" }).click();
  }
  await expect(status).toContainText("Vorlage „Aufbau“ gespeichert.");
  // Without a saved Aufbau the question never came up.
  await expect(confirmation).toBeHidden();
  await expect(status.getByRole("button", { name: "Rückgängig" })).toHaveCount(0);
  // Day 1 of the week (7 days ago) goes to tomorrow, day 2 to the day after.
  await open.click();
  await dialog.locator(".edit-row", { hasText: "Aufbau" }).getByRole("button", { name: "Ab morgen planen" }).click();
  await expect(status).toContainText(/„Aufbau“: \d+ Tage? geplant/);
  expect((await draftsOf(page, 1)).filter(([name]) => name === "Vorlage Müsli")).toEqual([["Vorlage Müsli", "08:00", "breakfast"]]);
  expect((await draftsOf(page, 2)).filter(([name]) => name === "Vorlage Pasta")).toEqual([["Vorlage Pasta", "19:00", "dinner"]]);
  // The same call again leaves those days alone and says so.
  await open.click();
  await dialog.locator(".edit-row", { hasText: "Aufbau" }).getByRole("button", { name: "Ab morgen planen" }).click();
  await expect(status).toContainText(/0 Tage geplant, \d+ Tage? hatten? schon Entwürfe/);
  expect((await draftsOf(page, 1)).filter(([name]) => name === "Vorlage Müsli")).toHaveLength(1);
  await removeNutritionEntries(page, ids, [0, 1, 2, 3, 4, 5, 6, 7]);
  // Eight days ahead plans nothing, so the button is gone there.
  for (let step = 1; step <= 8; step += 1) await page.locator("#nutritionNext").click();
  await expect(open).toBeHidden();
});

// #5069, #5085: "Offene Kalorien" on the expected day end (#5109) need no "bis jetzt"; "Tag mit Plan" stands closed under
// it with the row "mit Plan" inside, the food groups come closed above the meals, and each closed block stays as
// the athlete left it.
test("@responsive Tag mit Plan stands closed under Offene Kalorien with the row mit Plan and the blocks keep their state", async ({ page }) => {
  let value = 2580;
  let drafts = true;
  await page.route("**/api/nutrition/day**", async (route) => {
    const day = new URL(route.request().url()).searchParams.get("date") || await page.evaluate(() => timezoneDateKey(state.data?.profile?.timezone, new Date()));
    const eaten = meal(day, "e1", "07:30", "Haferflocken", 1400, false);
    const ahead = { ...meal(day, "d1", "23:30", "Nudeln laut Plan", value - 1400, true), missed: false };
    return route.fulfill({ json: {
      ok: true, date: day, entry_count: 1, entries: [eaten], drafts: drafts ? [ahead] : [],
      total_kcal: 1400, total_carbs_g: 50, total_protein_g: 20, total_fat_g: 10,
      plan: drafts ? {
        against_targets: { kcal: { value, target: 3400 }, carbs_g: { value: 300, target: [320, 480], status: "below", by: 20 }, fat_g: { value: 80, target: [60, 90], status: "within" } },
        protein_target: { value: 130, target: 140 }, eaten: { kcal: 1400 }, proposed: { kcal: value - 1400 },
      } : null,
    } });
  });
  await page.route("**/api/nutrition/plan/groups**", (route) => route.fulfill({ json: {
    ok: true, from: "2026-12-12", to: "2026-12-18", floors: { fish: { floor_g: 120, known_g: 60, status: "open" } },
    unknown: { entries: 0, kcal: 0 }, new_foods: {},
  } }));
  await page.route("**/api/body/energy*", async (route) => {
    try {
      const response = await route.fetch();
      const data = await response.json();
      await route.fulfill({ response, json: { ...data, day_partial: true, goal: { goal: "lose", goal_kcal: 300, effective_kcal: 300, source: "cunningham", basis: "expected", total_kcal: 3700, target_kcal: 3400, eaten_kcal: 1400, remaining_kcal: 2000 } } });
    } catch (error) {
      if (!/Response has been disposed|Target page, context or browser has been closed/.test(String(error))) throw error;
    }
  });
  await page.goto("/#nutrition/diary");
  const rows = page.locator("#nutritionEnergy .energy-goal > p, #nutritionPlan .energy-goal > p");
  await expect(rows).toHaveText(["Offene Kalorien2.000 kcal", "Offene Kalorien mit Plan820 kcal"]);
  const plan = page.locator('#nutritionPlan details[data-fold="plan"]');
  await expect(plan).toHaveJSProperty("open", false);
  await expect(plan.locator("summary")).toHaveText("Tag mit Plannoch 820 kcal");
  await expect(page.locator("#nutritionTotals .nutrition-draft-total")).toHaveCount(0);
  const ahead = plan.locator("[data-energy-plan]");
  await expect(ahead).toBeHidden();
  await expect(ahead.locator("progress")).toHaveAttribute("max", "3400");
  await expect(ahead.locator("progress")).toHaveAttribute("value", "2580");
  await expect(ahead.locator("li")).toHaveText(["gegessen 1.400 + geplant 1.180", "Ziel ganzer Tag 3.400"]);
  // The order: totals, Offene Kalorien, Tag mit Plan, the closed blocks, the food groups, the meals.
  const order = await page.evaluate(() => ["#nutritionTotals", "#nutritionEnergy", "#nutritionPlan", "#nutritionEnergyMore", "#nutritionGroups", "#nutritionEntries"].map((selector) => Math.round(document.querySelector(selector).getBoundingClientRect().top)));
  expect(order).toEqual([...order].sort((a, b) => a - b));
  await expect(page.locator("#nutritionPlan .nutrition-plan-tile").first()).toContainText("Energie");
  // The blocks start closed, each with its key value or title only; an opened one stays open on the next visit.
  const folds = page.locator("details.diary-fold");
  await expect(folds.first()).toBeAttached();
  expect(await folds.evaluateAll((nodes) => nodes.length > 1 && nodes.every((node) => !node.open))).toBe(true);
  // #5115: "Energieverbrauch" names no day total in its title row.
  await expect(page.locator('#nutritionEnergyMore details[data-fold="energyUsage"] > summary')).toHaveText("Energieverbrauch");
  const groups = page.locator("#nutritionGroups details");
  // The state is written when the block's toggle event fires, which comes after the click returns.
  const saved = () => page.evaluate(() => JSON.parse(localStorage.getItem("diaryFolds") || "{}").groups);
  await groups.locator("summary").click();
  await expect.poll(saved).toBe(true);
  await page.reload();
  await expect(page.locator("#nutritionGroups details")).toHaveJSProperty("open", true);
  await expect(page.locator("#nutritionEnergyMore details").first()).toHaveJSProperty("open", false);
  await page.locator("#nutritionGroups summary").click();
  await expect.poll(saved).toBe(false);
  await page.reload();
  await expect(page.locator("#nutritionGroups details")).toHaveJSProperty("open", false);
  // "Tag mit Plan" keeps its state the same way.
  const planSaved = () => page.evaluate(() => JSON.parse(localStorage.getItem("diaryFolds") || "{}").plan);
  await plan.locator("summary").click();
  await expect.poll(planSaved).toBe(true);
  await page.reload();
  await expect(plan).toHaveJSProperty("open", true);
  await expect(ahead).toBeVisible();
  // The row follows the plan: a changed total moves it, no draft ahead takes it away with the plan.
  value = 3000;
  await page.evaluate(() => loadNutrition({ preserve: true }));
  await expect(rows).toHaveText(["Offene Kalorien2.000 kcal", "Offene Kalorien mit Plan400 kcal"]);
  await expect(ahead).not.toHaveClass(/is-over/);
  // The athlete's day (#5085): a plan over the whole day's target says so in its head, and its bar is orange,
  // not the colour of a reached target.
  value = 3753;
  await page.evaluate(() => loadNutrition({ preserve: true }));
  await expect(plan.locator("summary")).toHaveText("Tag mit Plan353 kcal über Ziel");
  await expect(rows.nth(1)).toHaveText("Offene Kalorien mit Plan353 kcal über Ziel");
  await expect(ahead).toHaveClass(/is-over/);
  const colours = await ahead.locator("progress").evaluate((bar) => [getComputedStyle(bar).getPropertyValue("--bar").trim(), getComputedStyle(document.documentElement).getPropertyValue("--orange").trim()]);
  expect(colours[0]).toBe(colours[1]);
  drafts = false;
  await page.evaluate(() => loadNutrition({ preserve: true }));
  await expect(page.locator("[data-energy-plan]")).toHaveCount(0);
  await expect(rows).toHaveText(["Offene Kalorien2.000 kcal"]);
  await expect(page.locator("#nutritionPlan .nutrition-plan")).toHaveCount(0);
  await expect(page.locator("#nutritionGroups details")).toHaveCount(0);
});

// #5085: "Mahlzeitenvorschläge" in Körper turns the drafts off with one tap: a kept draft shows nowhere, every way
// to a new one goes and the server refuses one; on again, the draft is back. The tap has "Rückgängig".
test("@responsive Mahlzeitenvorschläge off hides the drafts and every way to plan one", async ({ page }) => {
  await page.goto("/#nutrition/diary");
  await expect(page.locator("#appShell")).toBeVisible();
  const id = await page.evaluate(async () => (await api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: addDateKey(todayIso(), 1), meal_type: "dinner", description: "Schalter Entwurf", kcal: 600, planned: true }) })).entry.id);
  const saved = () => page.evaluate(async () => (await api("/api/profile")).profile.meal_drafts);
  try {
    // Tomorrow is seen with its draft first, so the device keeps it; the diary stays on tomorrow below.
    await page.locator("#nutritionNext").click();
    await expect(page.locator(".nutrition-draft", { hasText: "Schalter Entwurf" })).toHaveCount(1);
    await page.goto("/#nutrition/body");
    const row = page.locator("#mealDraftsRow");
    const toggle = row.getByRole("checkbox", { name: "Mahlzeitenvorschläge" });
    await expect(toggle).toBeChecked();
    await expect(row).toContainText("An");
    await row.locator("label.chip").click();
    await expect.poll(saved).toBe("off");
    await expect(page.locator("#toast")).toContainText("Mahlzeitenvorschläge aus.");
    await expect(page.locator("#mealDraftsRow")).toContainText("Aus");
    await page.goto("/#nutrition/diary");
    await expect(page.locator("#nutritionDate")).toHaveValue(await page.evaluate(() => addDateKey(todayIso(), 1)));
    await expect(page.locator("#nutritionEmptyDay")).toBeVisible();
    await expect(page.locator(".nutrition-draft")).toHaveCount(0);
    await expect(page.locator("#nutritionPlan")).toBeEmpty();
    for (const name of ["+ Entwurf", "Wochenvorlagen", "Einkaufsliste"]) await expect(page.getByRole("button", { name, exact: true })).toBeHidden();
    const refused = await page.evaluate(() => api("/api/nutrition/entry", { method: "POST", body: JSON.stringify({ meal_date: addDateKey(todayIso(), 1), meal_type: "lunch", description: "Nein", kcal: 1, planned: true }) }).then(() => "saved", (error) => error.message));
    expect(refused).toContain("Mahlzeitenvorschläge sind im Profil ausgeschaltet");
    // On again, the kept draft is back.
    await page.goto("/#nutrition/body");
    await page.locator("#mealDraftsRow label.chip").click();
    await expect.poll(saved).toBe("");
    await page.goto("/#nutrition/diary");
    await expect(page.locator("#nutritionDate")).toHaveValue(await page.evaluate(() => addDateKey(todayIso(), 1)));
    await expect(page.locator(".nutrition-draft", { hasText: "Schalter Entwurf" })).toHaveCount(1);
    await expect(page.getByRole("button", { name: "+ Entwurf", exact: true })).toBeVisible();
  } finally {
    await page.evaluate(() => api("/api/profile", { method: "PUT", body: JSON.stringify({ meal_drafts: "" }) }));
    await removeNutritionEntries(page, [id]);
  }
});
