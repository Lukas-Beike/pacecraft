// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");

async function openCoach(page) {
  await page.goto("/#coach");
  await expect(page.locator("#appShell")).toBeVisible();
  await expect(page.locator("#chatPanel")).toHaveClass(/active/);
  await expect(page.locator("#messageInput")).toBeVisible();
}

test("composer puts the textarea on a full-width row with controls below, or on one row on a low screen @responsive", async ({ page }) => {
  await openCoach(page);
  const form = await page.locator("#chatForm").boundingBox();
  const textarea = await page.locator("#messageInput").boundingBox();
  const attachment = await page.locator("#attachmentButton").boundingBox();
  const send = await page.locator("#sendButton").boundingBox();
  if (page.viewportSize().height < 500) {
    // Phone landscape: input and controls share one row (#1784).
    expect(attachment.x).toBeGreaterThanOrEqual(textarea.x + textarea.width - 1);
    expect(attachment.y).toBeLessThan(textarea.y + textarea.height);
  } else {
    expect(textarea.width).toBeGreaterThanOrEqual(form.width * 0.85);
    expect(attachment.y).toBeGreaterThanOrEqual(textarea.y + textarea.height - 1);
  }
  expect(attachment.x + attachment.width).toBeLessThanOrEqual(send.x);
});

test("composer height does not change while busy @responsive", async ({ page }) => {
  await openCoach(page);
  const idleHeight = (await page.locator("#chatForm").boundingBox()).height;
  await page.evaluate(() => {
    document.querySelector("#chatForm").classList.add("is-busy");
    document.querySelector("#steerButton").hidden = false;
    document.querySelector("#cancelChatButton").hidden = false;
  });
  try {
    const busyHeight = (await page.locator("#chatForm").boundingBox()).height;
    expect(Math.abs(busyHeight - idleHeight)).toBeLessThanOrEqual(2);
  } finally {
    await page.evaluate(() => {
      document.querySelector("#chatForm").classList.remove("is-busy");
      document.querySelector("#steerButton").hidden = true;
      document.querySelector("#cancelChatButton").hidden = true;
    });
  }
});

test("Enter sends on desktop and inserts a line break on touch @responsive", async ({ page }, testInfo) => {
  await openCoach(page);
  const input = page.locator("#messageInput");
  const touchProject = testInfo.project.name.startsWith("mobile");
  await expect(input).toHaveAttribute("enterkeyhint", touchProject ? "enter" : "send");
  await page.evaluate(() => {
    window.__composerSubmits = 0;
    document.querySelector("#chatForm").addEventListener("submit", (event) => {
      event.preventDefault();
      event.stopImmediatePropagation();
      window.__composerSubmits += 1;
    }, { capture: true });
  });
  await input.fill("Erste Zeile");
  await input.press("Enter");
  if (touchProject) {
    await expect(input).toHaveValue("Erste Zeile\n");
    expect(await page.evaluate(() => window.__composerSubmits)).toBe(0);
  } else {
    await expect.poll(() => page.evaluate(() => window.__composerSubmits)).toBe(1);
    await input.press("Shift+Enter");
    await expect(input).toHaveValue("Erste Zeile\n");
  }
  await input.fill("");
});

test("single-line draft shows no textarea scrollbar @responsive", async ({ page }) => {
  await openCoach(page);
  const input = page.locator("#messageInput");
  await input.fill("Kurze Frage an den Coach");
  const metrics = await input.evaluate((element) => ({
    scrollHeight: element.scrollHeight,
    clientHeight: element.clientHeight,
  }));
  expect(metrics.scrollHeight).toBeLessThanOrEqual(metrics.clientHeight);
  // The field grows with its content up to max-height, scrolls only beyond it, and shrinks back.
  const height = () => input.evaluate((element) => element.getBoundingClientRect().height);
  const single = await height();
  await input.fill(["Zeile 1", "Zeile 2", "Zeile 3"].join(String.fromCharCode(10)));
  expect(await height()).toBeGreaterThan(single);
  await input.fill(Array.from({ length: 60 }, (_, index) => `Zeile ${index + 1}`).join(String.fromCharCode(10)));
  const full = await input.evaluate((element) => ({ scrolls: element.scrollHeight > element.clientHeight, overflow: getComputedStyle(element).overflowY, height: element.getBoundingClientRect().height, max: Number.parseFloat(getComputedStyle(element).maxHeight) }));
  expect(full).toMatchObject({ scrolls: true, overflow: "auto" });
  expect(full.height).toBeLessThanOrEqual(full.max + 1);
  await input.fill("");
  expect(await height()).toBeLessThanOrEqual(single + 1);
});

test("analysis and plan menu prefills the chosen period with its request kind and sends nothing @responsive", async ({ page }) => {
  await openCoach(page);
  await page.evaluate(() => {
    state.quickTemplatesVisible = true;
    renderQuickMessageTemplates();
    window.__quickSubmit = null;
    document.querySelector("#chatForm").addEventListener("submit", (event) => {
      event.preventDefault();
      event.stopImmediatePropagation();
      const input = document.querySelector("#messageInput");
      window.__quickSubmit = true;
    }, { capture: true });
  });
  const trigger = page.getByRole("button", { name: "Analyse & Plan" });
  await trigger.click();
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("menuitem", { name: "Einheit analysieren" })).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(page.getByRole("menuitem", { name: "Fortschritt 4 Wo." })).toBeFocused();
  const target = await page.getByRole("menuitem", { name: "Plan 3 Wo." }).boundingBox();
  expect(target.width).toBeGreaterThanOrEqual(44);
  expect(target.height).toBeGreaterThanOrEqual(44);
  await page.keyboard.press("Escape");
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await trigger.click();
  await page.getByRole("menuitem", { name: "Plan 3 Wo." }).click();
  const sent = await page.evaluate(() => ({ kind: document.querySelector("#messageInput").dataset.requestKind, message: document.querySelector("#messageInput").value, submitted: window.__quickSubmit }));
  expect(sent.submitted).toBeNull();
  expect(sent.kind).toBe("plan_block");
  expect(sent.message).toContain("3 Wochen");
  await page.evaluate(() => { document.querySelector("#messageInput").value = ""; });
  await trigger.click();
  const adjust = page.getByRole("menuitem", { name: "Woche anpassen" });
  await expect(adjust).toBeVisible();
  const box = await adjust.boundingBox();
  expect(box.height).toBeGreaterThanOrEqual(44);
  await adjust.click();
  const adjusted = await page.evaluate(() => ({ kind: document.querySelector("#messageInput").dataset.requestKind, submitted: window.__quickSubmit }));
  expect(adjusted).toEqual({ kind: "adjust_week", submitted: null });
});

test("composer plus menu prefills a session analysis anytime and fits the viewport @responsive", async ({ page }) => {
  await openCoach(page);
  await page.evaluate(() => {
    state.quickTemplatesVisible = false;
    renderQuickMessageTemplates();
    window.__quickSubmit = null;
    document.querySelector("#chatForm").addEventListener("submit", (event) => {
      event.preventDefault();
      event.stopImmediatePropagation();
      const input = document.querySelector("#messageInput");
      window.__quickSubmit = true;
    }, { capture: true });
  });
  const trigger = page.locator("#attachmentButton");
  await trigger.click();
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
  const menu = page.locator("#composerPlusMenu");
  await expect(menu).toBeVisible();
  await expect(page.locator("#composerPlusMenu").getByRole("menuitem", { name: "Datei anhängen" })).toBeFocused();
  const viewport = page.viewportSize();
  const box = await menu.boundingBox();
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
  expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
  await expect(menu.getByRole("menuitem", { name: "Morgen-Check-in" })).toBeVisible();
  for (const item of await menu.getByRole("menuitem").all()) {
    const target = await item.boundingBox();
    expect(target.height).toBeGreaterThanOrEqual(44);
    expect(target.width).toBeGreaterThanOrEqual(44);
  }
  await page.keyboard.press("Escape");
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await expect(trigger).toBeFocused();
  await trigger.click();
  await menu.getByRole("menuitem", { name: "Einheit analysieren" }).click();
  const sent = await page.evaluate(() => ({ kind: document.querySelector("#messageInput").dataset.requestKind, submitted: window.__quickSubmit }));
  expect(sent).toEqual({ kind: "session_analysis", submitted: null });
  await trigger.click();
  const chooser = page.waitForEvent("filechooser");
  await menu.getByRole("menuitem", { name: "Datei anhängen" }).click();
  await chooser;
});
