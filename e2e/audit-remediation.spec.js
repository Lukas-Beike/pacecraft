const { test, expect } = require("@playwright/test");

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#loginDialog")).toBeHidden();
  await page.waitForFunction(() => state.initialStateLoaded);
});

test("profile edits made while saving remain dirty and visible", async ({ page }) => {
  await page.evaluate(() => {
    const original = window.fetch.bind(window);
    window.fetch = (url, options) => url === "/api/profile" && options?.method === "PUT"
      ? new Promise((resolve) => { window.releaseSave = () => resolve(new Response(options.body, { headers: { "Content-Type": "application/json" } })); })
      : original(url, options);
    const form = document.querySelector("#profileForm");
    form.elements.name.value = "Submitted name";
    state.profileDirty = true;
    window.saveFinished = saveProfile({ preventDefault() {}, currentTarget: form });
  });
  await page.evaluate(() => {
    document.querySelector("#profileForm").elements.name.value = "New unsaved name";
    document.querySelector("#profileForm").dispatchEvent(new Event("input"));
    window.releaseSave();
  });
  await page.evaluate(() => window.saveFinished);
  expect(await page.evaluate(() => ({ dirty: state.profileDirty, name: document.querySelector("#profileForm").elements.name.value })))
    .toEqual({ dirty: true, name: "New unsaved name" });
});

test("history and library cursors expose and append another page once", async ({ page }) => {
  await expect.poll(() => page.evaluate(() => state.loadPromise === null)).toBe(true);
  await page.evaluate(() => {
    state.stateEventSource?.close();
    clearTimeout(state.stateEventRefreshTimer);
    clearTimeout(state.stateEventReconnectTimer);
    clearTimeout(state.chatStatusTimer);
    const original = window.fetch.bind(window);
    window.fetch = (url, options) => {
      if (String(url).includes("cursor=synthetic-history")) return Promise.resolve(new Response(JSON.stringify({ generation: state.data.messages_generation, messages: [{ id: 1, role: "user", content: "Older synthetic message" }], next_cursor: null })));
      if (String(url).includes("cursor=synthetic-library")) return Promise.resolve(new Response('{"workouts":[{"id":"older-template","name":"Older synthetic template","type":"Ride"}],"next_cursor":null}'));
      return original(url, options);
    };
    state.data.messages = [{ id: 2, role: "assistant", content: "Current synthetic message" }];
    state.data.messages_next_cursor = "synthetic-history";
    renderMessages(state.data.messages);
  });
  // The visible button may already have been consumed by the automatic top-of-chat loader; the button stays the fallback.
  await page.evaluate(() => document.querySelector('#messages [data-page-area="chat"]')?.click());
  await expect.poll(() => page.evaluate(() => state.data.messages.map((item) => item.id))).toEqual([1, 2]);
  await page.evaluate(() => {
    state.data.library = [];
    state.data.library_next_cursor = "synthetic-library";
    renderLibrary([]);
    document.querySelector("#library [data-page-area=library]").click();
  });
  await expect.poll(() => page.evaluate(() => state.data.library.map((item) => item.id))).toEqual(["older-template"]);
});
