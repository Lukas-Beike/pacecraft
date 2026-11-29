const { test, expect } = require("@playwright/test");

// The weight save and the sync status are answered here, so the fixture keeps its state and no
// provider is involved; routes need the worker blocked (#3842).
test.use({ serviceWorkers: "block" });

// #4267 (option B): the save answers at once, the toast follows the Garmin and Wahoo pushes through
// the sync poll and ends on the done line, or on the existing pending text when a push failed.
async function saveWithPushes(page, finished) {
  const pushes = { phase: "running", day: "" };
  await page.route(/\/api\/body\/weight$/, (route) => (route.request().method() === "PUT"
    ? route.fulfill({ json: { entries: [], remote: "running", remote_wahoo: "running" } })
    : route.fallback()));
  await page.route(/\/api\/sync\/status$/, async (route) => {
    try {
      const response = await route.fetch();
      const body = await response.json();
      const running = pushes.phase === "running";
      body.body_push = running
        ? { garmin: { running: [pushes.day], pending: [] }, wahoo: { running: true, pending: true } }
        : finished(pushes.day);
      await route.fulfill({ response, json: body });
    } catch {
      // The test ended with a request still in flight.
    }
  });
  await page.goto("/#nutrition/body");
  await page.getByRole("button", { name: "Gewicht eintragen" }).first().click();
  await expect(page.locator("#weightDialog")).toBeVisible();
  pushes.day = await page.locator("#weightDialogForm [name=date]").inputValue();
  await page.locator("#weightDialogKg").fill("78.4");
  await page.locator("#weightDialogSave").click();
  await expect(page.locator("#weightDialog")).toBeHidden();
  const toast = page.locator("#toast");
  await expect(toast).toContainText("Gewicht 78,4 kg");
  await expect(toast).toContainText("gespeichert.");
  await expect(toast.getByRole("button", { name: "Rückgängig" })).toBeVisible();
  await expect(toast.locator(".body-push")).toHaveText("An Garmin und Wahoo senden…");
  await expect(toast.locator(".body-push .button-spinner")).toBeVisible();
  pushes.phase = "done";
  return toast.locator(".body-push");
}

test("@responsive a weight save shows the push line and then the done line", async ({ page }) => {
  const line = await saveWithPushes(page, () => ({ garmin: { running: [], pending: [] }, wahoo: { running: false, pending: false } }));
  await expect(line).toHaveText("✓ In Garmin und Wahoo gespeichert");
  await expect(line.locator(".button-spinner")).toHaveCount(0);
});

test("@responsive a failed push shows the existing pending text", async ({ page }) => {
  const line = await saveWithPushes(page, (day) => ({ garmin: { running: [], pending: [day] }, wahoo: { running: false, pending: false } }));
  await expect(line).toHaveText("✓ In Wahoo gespeichert · Garmin-Sync fehlgeschlagen – wird erneut versucht.");
});

// #4378: the saved value and the receipt show before the performance re-read answers.
for (const [name, button, dialog, field, save, metric, input, shown] of [
  ["weight", "Gewicht eintragen", "#weightDialog", "#weightDialogKg", "#weightDialogSave", "weight_kg", "91.3", "91,3 kg"],
  ["body fat", "Körperfett eintragen", "#bodyFatDialog", "#bodyFatDialogPct", "#bodyFatDialogSave", "body_fat_pct", "23.7", "23,7 %"],
]) {
  test(`@responsive a saved ${name} and its receipt show before the performance re-read finishes`, async ({ page }) => {
    await page.route(/\/api\/body\/(weight|body-fat)$/, (route) => (route.request().method() === "PUT"
      ? route.fulfill({ json: { entries: [] } })
      : route.fallback()));
    const gate = { open: false, release: null };
    const released = new Promise((resolve) => { gate.release = resolve; });
    await page.route(/\/api\/performance$/, async (route) => {
      if (gate.open) await released;
      try { await route.fallback(); } catch { /* The test ended with a request still in flight. */ }
    });
    await page.goto("/#nutrition/body");
    const row = page.locator(`[data-body-overview] [data-metric='${metric}'] td`).first();
    await expect(row).toBeVisible();
    // The skinfold read finishes first, so the body fat row is settled before the save.
    await expect.poll(() => page.evaluate(() => Boolean(skinfoldRead))).toBe(true);
    await expect(row).not.toHaveText(shown);
    await page.getByRole("button", { name: button }).first().click();
    await expect(page.locator(dialog)).toBeVisible();
    await page.locator(field).fill(input);
    gate.open = true;
    await page.locator(save).click();
    await expect(page.locator(dialog)).toBeHidden();
    await expect(row).toHaveText(shown);
    await expect(page.locator("#toast")).toContainText(`${shown.replace(/ .*/, "")}`);
    await expect(page.locator("#toast").getByRole("button", { name: "Rückgängig" })).toBeVisible();
    gate.release();
    // The re-read replaces the shown value with the server's version, which the mocked save never stored.
    await expect(row).not.toHaveText(shown);
  });
}

test("@responsive a failed performance re-read keeps the receipt and its Undo", async ({ page }) => {
  await page.route(/\/api\/body\/weight$/, (route) => (route.request().method() === "PUT"
    ? route.fulfill({ json: { entries: [] } })
    : route.fallback()));
  const failing = { on: false };
  await page.route(/\/api\/performance$/, (route) => (failing.on
    ? route.fulfill({ status: 500, json: { error: "Werte nicht lesbar" } })
    : route.fallback()));
  await page.goto("/#nutrition/body");
  await page.getByRole("button", { name: "Gewicht eintragen" }).first().click();
  await expect(page.locator("#weightDialog")).toBeVisible();
  await page.locator("#weightDialogKg").fill("91.3");
  failing.on = true;
  await page.locator("#weightDialogSave").click();
  const toast = page.locator("#toast");
  await expect(toast).toContainText("Werte nicht lesbar");
  await expect(toast).toContainText("Gewicht 91,3 kg");
  await expect(toast.getByRole("button", { name: "Rückgängig" })).toBeVisible();
});
