// Fixture: in-app Coach on (#4598).
const { test, expect } = require("@playwright/test");

test("attachments can be removed, rejected and sent with an empty text draft", { tag: "@responsive" }, async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.evaluate(() => jumpToLatestMessages());
  await expect(page.locator("#attachmentButton svg")).toBeVisible();
  const buttonBox = await page.locator("#attachmentButton").boundingBox();
  const iconBox = await page.locator("#attachmentButton svg").boundingBox();
  expect(Math.abs(buttonBox.x + buttonBox.width / 2 - iconBox.x - iconBox.width / 2)).toBeLessThan(1);
  expect(Math.abs(buttonBox.y + buttonBox.height / 2 - iconBox.y - iconBox.height / 2)).toBeLessThan(1);
  await expect(page.locator("#attachmentButton")).toHaveAttribute("aria-label", "Aktionen und Anhänge");
  const file = { name: "route.gpx", mimeType: "application/gpx+xml", buffer: Buffer.from('<gpx><rte><rtept lat="0" lon="0"/><rtept lat="0" lon="0.01"/></rte></gpx>') };
  await page.locator("#attachmentInput").setInputFiles(file);
  await expect(page.locator("#chatAttachments")).toContainText("route.gpx");
  await expect(page.locator("#sendButton")).toBeEnabled();
  await page.getByRole("button", { name: "Anhang route.gpx entfernen" }).click();
  await expect(page.locator("#chatAttachments")).toBeHidden();
  await expect(page.locator("#sendButton")).toBeDisabled();
  await page.locator("#attachmentInput").setInputFiles({ ...file, buffer: Buffer.from('invalid GPX') });
  await page.locator("#sendButton").click();
  await expect(page.locator("#chatAttachments")).toContainText("route.gpx");
  await expect(page.locator("#sendButton")).toBeEnabled();
  await page.getByRole("button", { name: "Anhang route.gpx entfernen" }).click();
  await page.locator("#messageInput").fill("");
  await page.locator("#attachmentInput").setInputFiles([file, { name: "chart.png", mimeType: "image/png", buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aFOsAAAAASUVORK5CYII=', 'base64') }]);
  await expect(page.locator("#chatAttachments button")).toHaveCount(2);
  await page.locator("#sendButton").click();
  await expect(page.locator("#chatAttachments")).toBeHidden();
  await expect(page.locator("#messages")).toContainText("chart.png");
  await page.reload();
  await expect(page.locator("#messages")).toContainText("route.gpx");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBeTruthy();
});

// #3044: the worker's first claim can land while the first message is sent, and page.route
// does not see a request the worker took (Playwright #1090), so the send went out uncounted.
test.describe("queued attachments", () => {
  test.use({ serviceWorkers: "block" });

test("attachments stay with their own queued message", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.evaluate(() => jumpToLatestMessages());
  const requests = [];
  let releaseFirst;
  const gate = new Promise(resolve => { releaseFirst = resolve; });
  await page.route("**/api/chat/stream", async route => {
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) await gate;
    await route.continue();
  });
  const file = name => ({ name, mimeType: "application/gpx+xml", buffer: Buffer.from('<gpx><rte><rtept lat="0" lon="0"/></rte></gpx>') });
  await page.locator("#messageInput").fill("First route");
  await page.locator("#attachmentInput").setInputFiles(file("first.gpx"));
  await page.locator("#sendButton").click();
  await expect.poll(() => requests.length).toBe(1);
  await page.locator("#messageInput").fill("Second route");
  await page.locator("#attachmentInput").setInputFiles(file("second.gpx"));
  await page.locator("#sendButton").click();
  releaseFirst();
  await expect.poll(() => requests.length).toBe(2);
  expect(requests.map(request => [request.message, request.attachments[0].name])).toEqual([
    ["First route", "first.gpx"], ["Second route", "second.gpx"],
  ]);
});

test("@responsive a small undecodable image falls back to attachment and allows a valid image afterwards", async ({ page }) => {
  const validPng = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64");
  await page.goto("/");
  await expect(page.locator("#appShell")).toBeVisible();
  await page.evaluate(() => jumpToLatestMessages());
  await page.locator("#attachmentInput").setInputFiles({ name: "broken.png", mimeType: "image/png", buffer: Buffer.from("not an image") });
  await expect(page.locator("#chatAttachments")).toContainText("broken.png");
  await expect(page.locator("#sendButton")).toBeEnabled();
  await page.locator("#attachmentInput").setInputFiles({ name: "label.png", mimeType: "image/png", buffer: validPng });
  await expect(page.locator("#chatAttachments")).toContainText("label.png");
  await expect(page.locator("#sendButton")).toBeEnabled();
});
});
