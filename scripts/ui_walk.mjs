// Headless read-only walk through the running app at phone and desktop width.
//
//   node scripts/ui_walk.mjs {--url <app address> | --url-file <file>} --password-file <secret file>
//     --out-dir <new scratchpad dir> [--compare <previous walk's out-dir or its ui-walk.json>]
//
// Logs in with the password read from the file (never printed or passed on a
// command line), opens each main view, takes screenshots, measures time to rendered content,
// runs the sub-function STEPS of each view (open, assert non-empty, time),
// records the service-worker cache name and asset versions, and logs out.
// It presses no control that saves, syncs, deletes or sends. Exit 0 no error,
// 1 a view or step failed or logged errors, 2 bad input or login refused.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const VIEWS = ["nutrition", "more"];
export const WIDTHS = { phone: { width: 412, height: 915 }, desktop: { width: 1280, height: 900 } };

// The password file is only read: the temp directory or the folder where a T3
// secret request delivers files, never the repository (#2527).
export const T3_SECRETS = path.join(os.homedir(), ".t3", "userdata", "secrets");
// Links are followed and Windows paths compare without case, as in prod_client.py.
// A path that does not exist yet resolves through its nearest existing parent, so
// a new directory under a link is judged by where the link leads (#2615).
const realPath = (target) => {
  const resolved = path.resolve(target);
  try {
    return fs.realpathSync.native(resolved);
  } catch (error) {
    // Only a missing path resolves through its parent; a dangling link, a loop or an
    // unreadable path resolves to nothing, which no guard accepts.
    if (error.code !== "ENOENT" || fs.lstatSync(resolved, { throwIfNoEntry: false })) return "";
    const parent = path.dirname(resolved);
    return parent === resolved ? resolved : path.join(realPath(parent), path.basename(resolved));
  }
};
const folded = (target) => (process.platform === "win32" ? target.toLowerCase() : target) + path.sep;

// The path as given and the file a link leads to must both lie in one of the
// roots and outside the repository; a path that does not exist yet is judged
// through its nearest existing parent (#2615).
function confined(target, roots, refused) {
  const resolved = path.resolve(os.tmpdir(), String(target));
  const repository = [folded(ROOT), folded(realPath(ROOT))];
  const checks = [
    [resolved, roots.map((root) => path.resolve(root))],
    [realPath(resolved), roots.map(realPath)],
  ];
  for (const [candidate, bases] of checks) {
    const where = folded(candidate);
    if (repository.some((repo) => where.startsWith(repo)) || !bases.some((base) => where.startsWith(folded(base)))) {
      throw refused;
    }
  }
  return resolved;
}

// Every file the walk reads or writes lives in the system temp directory (the
// session scratchpad), never in the repository or anywhere else a path could reach.
export function scratchPath(target) {
  return confined(target, [os.tmpdir()], new Error("files must be in the system temp directory"));
}

// --compare takes the previous walk's out-dir or its ui-walk.json (#3346).
export function previousWalkPath(compare) {
  const given = scratchPath(compare);
  return fs.statSync(given, { throwIfNoEntry: false })?.isDirectory() ? scratchPath(path.join(given, "ui-walk.json")) : given;
}

// Writes one file of the walk by its fixed name (#2661): the out-dir is
// checked again right before the write and the file is created exclusively, so
// any entry already at the name (a file, a link or a hard link) stops the walk
// instead of being followed. Each walk needs a fresh --out-dir.
export const FRESH_OUT_DIR = "the out-dir already holds walk files; use a fresh --out-dir";
const stopLine = (error, fallback) => `FAIL ${error.stopText ?? (error.code === "EEXIST" ? FRESH_OUT_DIR : fallback)}`;
export function writeFresh(outDir, name, data) {
  const file = path.join(scratchPath(outDir), name);
  fs.writeFileSync(scratchPath(file), data, { flag: "wx" });
}

// Names the fix, the release skill's request step (#3354); no path or content.
export const SECRET_MISSING = "secret missing, empty or unreadable: request a new one with request_secret (file delivery)";
export function secretPath(target, secrets = T3_SECRETS) {
  if (!path.isAbsolute(String(target))) throw new Error("the password file path must be absolute");
  const refused = new Error("the password file must be in the system temp directory or the T3 secret folder");
  return confined(target, [os.tmpdir(), secrets], refused);
}

export function baseUrl(text) {
  const url = new URL(text);
  if (!["http:", "https:"].includes(url.protocol)) throw new Error("the app address must be an http(s) URL");
  return url.origin;
}

// The app address from --url, or from --url-file's one line in the scratchpad (#4125): a file keeps the address out
// of the command, which no substitution may bring in. The address is never printed.
export function appUrl(values) {
  if (Boolean(values.url) === Boolean(values["url-file"])) throw new Error("give exactly one of --url and --url-file");
  if (values.url) return baseUrl(values.url);
  const file = scratchPath(values["url-file"]);
  let text;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch {
    // A fixed message: the callers map an fs error to their own wording (secret, out-dir).
    throw new Error("cannot read --url-file");
  }
  const lines = text.trim().split(/\r?\n/);
  if (lines.length !== 1 || !lines[0].trim()) throw new Error("--url-file must hold one URL");
  return baseUrl(lines[0].trim());
}

// The cache name and asset versions are content hashes the server stamps.
export function releaseMarks(serviceWorker, indexHtml) {
  const cache = /const CACHE = "([^"]+)"/.exec(serviceWorker)?.[1] || null;
  const versions = [...indexHtml.matchAll(/\?v=([A-Za-z0-9_-]+)/g)].map((match) => match[1]);
  return { cache, assetVersions: [...new Set(versions)].sort((a, b) => a.localeCompare(b)) };
}

// How load times are measured; walks measured another way are not compared (#2581);
// since #3969 a loading text line also counts as not ready.
export const LOAD_MEASURE = "ready-text";
const EVENT_STREAM = "GET /api/state/events";
const READY_CAP_MS = 15000;
const QUIET_MS = 300;

export function compareLines(current, previous) {
  const lines = [];
  if (!previous) return lines;
  const same = current.marks.cache === previous.marks?.cache;
  lines.push(`info service-worker cache ${same ? "unchanged" : "changed"} since the previous walk`);
  // A step that passed before and is skipped now lost its data or its function: a finding, whatever the reason.
  for (const [key, step] of Object.entries(current.steps || {})) {
    const before = previous.steps?.[key];
    // A release skip (an older release, e.g. after a rollback) lost nothing (#3886).
    if (before?.status === "ok" && step.status === "skip" && !step.release) lines.push(`FAIL step ${key} passed in the previous walk, skipped now (${step.why})`);
    else if (before?.status === "ok" && step.status === "ok") lines.push(`info step ${key} ${step.ms} ms (was ${before.ms} ms)`);
  }
  if (previous.measure !== current.measure) {
    lines.push("info load times not compared: the previous walk measured them differently");
    return lines;
  }
  for (const [key, ms] of Object.entries(current.loadMs)) {
    const before = previous.loadMs?.[key];
    if (typeof before === "number") lines.push(`info load ${key} ${ms} ms (was ${before} ms)`);
  }
  return lines;
}

// Method and path of a request (no query or body); other hosts keep their origin, non-http(s) is skipped.
export function requestKey(method, url, appOrigin) {
  const parsed = new URL(url);
  if (!["http:", "https:"].includes(parsed.protocol)) return null;
  return `${method} ${parsed.origin === appOrigin ? "" : parsed.origin}${parsed.pathname}`;
}

// A view is loaded once its active panel shows no visible loading marker or
// "… wird geladen…" line (some views load behind a text line, #3969) and no
// request started for it has been open for QUIET_MS (the event stream stays open
// by design). Network idle never came on the Coach view since 2.1.6 (#2581).
export async function rendered(page, route, open) {
  const before = new Set(open.keys());
  const started = Date.now();
  await page.evaluate(async ([next, cap]) => {
    const done = new Promise((resolve) => {
      document.addEventListener("app:route-rendered", resolve, { once: true });
      setTimeout(resolve, cap);
    });
    if (globalThis.location.hash === `#${next}`) globalThis.location.hash = "";
    globalThis.location.hash = next;
    await done;
  }, [route, READY_CAP_MS]);
  const pending = () => [...new Set([...open].filter(([request, key]) => !before.has(request) && key !== EVENT_STREAM).map(([, key]) => key))];
  let quietSince = null;
  while (Date.now() - started < READY_CAP_MS) {
    const busy = await page.evaluate(() => {
      const panel = document.querySelector(".panel.active");
      // A loading line is a text element of its own, not a button label or a Coach message quoting one.
      const line = (node) => !node.children.length && node.textContent.trim().endsWith("wird geladen…") && !node.closest("button, #messages");
      return !panel || [...panel.querySelectorAll(".loading-state, [aria-busy='true'], .skeleton")].some((node) => node.checkVisibility()) || [...panel.querySelectorAll("p, div, span, small")].some((node) => line(node) && node.checkVisibility());
    }).catch(() => true);
    if (busy || pending().length) quietSince = null;
    else if (quietSince === null) quietSince = Date.now();
    else if (Date.now() - quietSince >= QUIET_MS) return { ms: quietSince - started, capped: false, open: [] };
    await page.waitForTimeout(50);
  }
  return { ms: Date.now() - started, capped: true, open: pending() };
}

// Views render asynchronously: wait briefly for a visible control. A disabled one (the calendar's
// "Nächste Woche" in the last loaded week, 1.12.2026) is not there: a click on it would wait for it to be
// enabled until Playwright's timeout. A click that still fails names its control in the stop line.
const CLICK_CAP_MS = 10000;
async function clickIfThere(locator) {
  const target = locator.filter({ visible: true }).first();
  try {
    await target.waitFor({ state: "visible", timeout: 3000 });
  } catch {
    return false;
  }
  if (!(await target.isEnabled().catch(() => false))) return false;
  await target.click({ timeout: CLICK_CAP_MS }).catch((error) => {
    throw Object.assign(error, { control: String(locator) });
  });
  return true;
}

// The stop line of an error that ends the walk: its name, the walk stage and the control a click waited for.
export function stoppedAt(error, stage) {
  // A fixed screenshot name already taken keeps its own stop line (FRESH_OUT_DIR).
  if (error.code === "EEXIST") return error;
  const control = error.control ? `, clicking ${error.control}` : "";
  return Object.assign(error, { stopText: error.stopText ?? `walk stopped (${error.name} at ${stage || "start"}${control})` });
}

// One declarative step per sub-function (#3009): optional `pre` opens (once), `each` names candidates
// tried in turn (up to MAX_CANDIDATES), `then` opens inside the candidate; the step is ok once `ready`
// shows a visible element that is not empty by `kind` (chart: drawn marks, numbers: a digit,
// options: a select with two or more options, text: any). `absent` = [scope, text] marks a candidate
// whose data does not exist; a visible `never` element fails the step once it is ready. `optional`
// steps depend on recorded data: with none they are skipped, and a later walk compares ok before /
// skipped now as a FAIL. A new user-visible function adds its step here, with `since`: the first
// release that carries it, so a walk of an older release skips it instead of failing (#3886).
// Controls are limited to opening, expanding and paging ones (isOpener); the label guard stops the rest.
export const STEP_KINDS = ["chart", "numbers", "options", "text", "labelled"];
const OPENERS = [
  /(^|\s)summary$/,
  /^a\[data-(more|nutrition)-segment="[a-z]+"\]$/,
];
const FORBIDDEN = /speicher|synchronis|send|lösch|exportier|rückgängig|einstellung|herunterlad|undo|save|delete|export/i;
export const isOpener = (selector) => OPENERS.some((pattern) => pattern.test(selector));
export const refusedLabel = (label) => FORBIDDEN.test(label || "");
const STEP_CAP_MS = 8000;
const CANDIDATE_CAP_MS = 2000;
const MAX_CANDIDATES = 14;
const NO_SESSION = "no such session";
// The longest one step may take over all its candidates.
const STEP_TOTAL_MS = 30000;
// The longest a step waits for the app's data loads to end before it starts.
const SETTLE_MS = 15000;
// Runs in the page: no data load of the app runs (a page without the app is always settled).
export const settled = () => !globalThis.AppState || (!globalThis.AppState.state.loadPromise && !globalThis.AppState.state.loadingAreas?.size);
// Runs in the page: a data load runs or the shown view marks itself as loading (2.1.26 cold start);
const loading = () => Boolean(globalThis.AppState?.state.loadPromise || globalThis.AppState?.state.loadingAreas?.size)
  || [...document.querySelectorAll(".panel.active :is(.loading-state, [aria-busy='true'], .skeleton)")].some((node) => node.checkVisibility());
// While the view shows it is loading, an element is waited for up to this long instead of the step's cap.
const LOADING_CAP_MS = 60000;
const tab = (area, segment) => `a[data-${area}-segment="${segment}"]`;
// What an optional step's skip names when the page still loads its data (#4348); its own fallback label follows.
const STILL_LOADING = ["still loading", ".panel.active .loading-state"];
export const STEPS = [
  { view: "nutrition", name: "Ernährung: Verlauf", covers: "Nutrition week", pre: [tab("nutrition", "week")], ready: "#nutritionWeek", kind: "numbers" },
  // Read-only: a window of 8 weeks without a long session has no card, the walk then skips it and says so (#4912).
  { view: "nutrition", name: "Ernährung: Verpflegung lange Einheiten", covers: "#4912 fuelling per long session", since: "3.0.8", pre: [tab("nutrition", "fuelling")], ready: "#nutritionFuellingCards .nutrition-fuelling-row .nutrition-fuelling-top", kind: "text", optional: true,
    saw: [STILL_LOADING, ["no long session in 8 weeks", "#nutritionFuellingCards > .tab-sync-detail"], ["card not loaded", null]] },
  // Read-only: each fuelling row names its stomach and has a button; the walk opens no dialog and saves nothing (#4925).
  { view: "nutrition", name: "Ernährung: Magen-Verträglichkeit", covers: "#4925 gut tolerance per session", since: "3.0.12", pre: [tab("nutrition", "fuelling")], ready: "#nutritionFuellingCards .nutrition-fuelling-stomach button", kind: "text", optional: true,
    saw: [STILL_LOADING, ["no long session in 8 weeks", "#nutritionFuellingCards > .tab-sync-detail"], ["card not loaded", null]] },
  // Read-only: the Verpflegung tab has the card only with an A race in the next 8 days or a stored plan; the walk opens no editor (#4913, #4984).
  { view: "nutrition", name: "Ernährung: Rennwoche", covers: "#4913 race week card", since: "3.0.9", pre: [tab("nutrition", "fuelling")], ready: "#nutritionRace [data-race-card] .nutrition-fuelling-top", kind: "text", optional: true,
    saw: [STILL_LOADING, ["no race in the next 8 days", "#nutritionFuellingCards > *"], ["card not loaded", null]] },
  // The body values' edit icons are svgs too, so the chart step waits for a body chart.
  { view: "nutrition", name: "Ernährung: Produktzähler", covers: "#3435 product use counts", pre: [tab("nutrition", "products")], opens: ['#nutritionProducts details[data-section="all"] > summary'], ready: "#nutritionProducts details[data-section='all'] .nutrition-usage", kind: "text" },
  { view: "nutrition", name: "Ernährung: Zuletzt genutzt", covers: "#3444 product last use", pre: [tab("nutrition", "products")], opens: ['#nutritionProducts details[data-section="all"] > summary'], ready: "#nutritionProducts details[data-section='all'] .nutrition-last-use", kind: "text" },
  // Read-only: the walk checks that a meal card has its pencil, it opens no dialog and saves nothing (#3948).
  // A day without meals skips it and says so, apart from a card that lost its pencil (2.2.40, #4342).
  { view: "nutrition", name: "Ernährung: Mahlzeit bearbeiten", covers: "#3948 meal pencil", since: "2.2.15", pre: [tab("nutrition", "diary")], ready: ".nutrition-card:has(.nutrition-card-head button[aria-label^='Mahlzeit bearbeiten']) h3", kind: "text", optional: true,
    saw: [["no meal logged today", "#nutritionEmptyDay:not([hidden])"], ["meal card without pencil", "#nutritionEntries .nutrition-card"], ["diary not loaded", null]] },
  // Read-only: the walk checks that the saved meals section is there, it opens no dialog and saves nothing (#3952).
  { view: "nutrition", name: "Ernährung: Gespeicherte Mahlzeiten", covers: "#3952 saved meals", pre: [tab("nutrition", "products")], ready: "#nutritionTemplates > details > summary", kind: "text" },
  { view: "nutrition", name: "Ernährung: Körper", covers: "Body analysis", pre: [tab("nutrition", "body")], ready: "#bodyAnalysisCharts [data-body-metric] svg", kind: "chart" },
  { view: "nutrition", name: "Ernährung: Körperwerte", covers: "#3402 weight and body fat with their pencils", pre: [tab("nutrition", "body")], ready: "#bodyAnalysisCharts [data-body-overview] [data-metric='weight_kg'] th small", kind: "text" },
  { view: "nutrition", name: "Ernährung: Energieverbrauch", covers: "#3099 #3252 energy card in the diary, #3550 übriger Alltag, #3577 Übriger Alltag, #3703 one source, #3723 provisional Übriger Alltag, #4457 Schritte & Treppen Stand", pre: [tab("nutrition", "diary")], opens: ["#nutritionEnergyMore [data-fold='energyUsage'] > summary"], ready: "#nutritionEnergyMore [data-fold='energyUsage'] .energy-usage", kind: "text" },
  { view: "nutrition", name: "Ernährung: Welche Quelle trifft", covers: "#3397 fit scale under Verlauf, #3723 mit Alltag ring, #3739 deficit edge means", pre: [tab("nutrition", "week")], ready: "#nutritionFitScale [data-energy-fit] [data-energy-fit-note]", kind: "text" },
  // Read-only: the MCP card shows its form; the walk creates and revokes no access (#4389).
  { view: "more", name: "Mehr: MCP-Zugänge", covers: "#4389 MCP access card", since: "2.2.46", pre: [tab("more", "connections")], opens: ["#connection-mcp > summary"], ready: "#mcpCredentialSubmit", kind: "text" },
  // The App tab: colour scheme and the push row (#3914); the walk never presses "Benachrichtigungen aktivieren".
  { view: "more", name: "Mehr: App", covers: "#3914 App tab and push notifications", since: "2.2.15", pre: [tab("more", "app")], ready: "#notificationSettings #notificationStatus", kind: "text" },
  // Read-only: the walk checks that the history section is there, it opens none and undoes nothing (#3954).
  { view: "more", name: "Mehr: Verlauf der Änderungen", covers: "#3954 change history", pre: [tab("more", "operations")], ready: "#changeHistorySection > summary", kind: "text" },
  // The current release's entry: a listed change, or only its collapsed "Technik (n)" (2.1.20).
  { view: "more", name: "Mehr: Betrieb, Änderungen", covers: "#2908 changelog", pre: [tab("more", "operations")], ready: ".release-changelog > ul > li, .release-changelog > .release-technical > summary", kind: "text", optional: true, saw: [STILL_LOADING, ["no changelog entry", null]] },
];

// Runs in the page; "ready", "shown" (a `never` element), "absent" or "" (not yet).
function probe([selector, kind, absent, never]) {
  const blank = (paint) => !paint || paint === "none" || paint === "transparent" || paint === "rgba(0, 0, 0, 0)";
  const drawn = (svg) => [...svg.querySelectorAll("path[d], rect, circle, polyline")].some((mark) => {
    const style = getComputedStyle(mark);
    if (style.visibility === "hidden" || Number(style.opacity) === 0 || mark.closest('[aria-hidden="true"]')) return false;
    if (blank(style.fill) && blank(style.stroke)) return false;
    const box = mark.getBBox();
    return box.width > 0 || box.height > 0;
  });
  const filled = {
    chart: (el) => (el.matches("canvas") ? el.width > 0 && el.height > 0 : [...(el.matches("svg") ? [el] : el.querySelectorAll("svg"))].some(drawn)),
    numbers: (el) => /\d/.test(el.textContent),
    options: (el) => (el.matches("select") ? el : el.querySelector("select"))?.options.length >= 2,
    text: (el) => el.textContent.trim().length > 0,
    // An icon button carries its name in aria-label (#4279).
    labelled: (el) => (el.getAttribute("aria-label") || el.textContent).trim().length > 0,
  }[kind];
  const shown = (query) => [...document.querySelectorAll(query)].filter((el) => el.checkVisibility());
  if (shown(selector).some((el) => filled(el))) return never && shown(never).length ? "shown" : "ready";
  return absent && shown(absent[0]).some((el) => el.textContent.includes(absent[1])) ? "absent" : "";
}

async function press(page, selector, nth = 0) {
  if (!isOpener(selector)) throw new RangeError("not an opening control");
  const target = page.locator(selector).filter({ visible: true }).nth(nth);
  await target.waitFor({ state: "visible", timeout: 3000 });
  const { label, open } = await target.evaluate((el) => ({ label: el.tagName === "SUMMARY" ? "" : el.getAttribute("aria-label") ?? el.textContent, open: el.tagName === "SUMMARY" && el.parentElement.open }));
  if (refusedLabel(label)) throw new RangeError("refused control");
  if (!open) await target.click();
  // A tab counts as open once it is the current one, so the previous tab's content never satisfies the step.
  if (selector.startsWith("a[")) await page.locator(`${selector}[aria-current="page"]`).filter({ visible: true }).first().waitFor({ timeout: 3000 });
}

// Views render asynchronously: give the first candidate a moment to appear.
async function candidateCount(page, each) {
  if (!each) return 1;
  const candidates = page.locator(each).filter({ visible: true });
  await candidates.first().waitFor({ timeout: 3000 }).catch(() => null);
  return Math.min(await candidates.count(), MAX_CANDIDATES);
}

// The step's element, waited for while the view shows it is loading (up to LOADING_CAP_MS), else for `timeout`.
async function waitReady(page, step, timeout) {
  const deadline = Date.now() + LOADING_CAP_MS;
  let waited = false;
  for (;;) {
    const outcome = await page.waitForFunction(probe, [step.ready, step.kind, step.absent || null, step.never || null], { timeout, polling: 50 }).then((handle) => handle.jsonValue()).catch(() => "empty");
    if (outcome !== "empty" || Date.now() > deadline) return outcome;
    const still = await page.evaluate(loading);
    // After a load it waited out, the step looks once more: the element may come with the load's end.
    if (!still && !waited) return outcome;
    waited = still;
  }
}

// The step's candidates: { result } once one is ready or shows a `never` element, else the counts.
async function tryCandidates(page, step, capMs, began) {
  const count = await candidateCount(page, step.each);
  let empty = 0;
  for (let index = 0; index < count && Date.now() - began < STEP_TOTAL_MS; index += 1) {
    const started = Date.now();
    const outcome = await tryCandidate(page, step, index, capMs);
    const leaked = outcome === "ready" ? await leakedValues(page) : "";
    const result = leaked ? { status: "fail", why: `shows ${leaked}` } : { ready: { status: "ok" }, shown: { status: "fail", why: `shows ${step.never}` } }[outcome];
    if (result) return { result: { ...result, ms: Date.now() - started }, count, empty };
    if (outcome === "empty") empty += 1;
  }
  return { count, empty };
}

// Texts written by people that may quote any word: the Coach chat (German prose says "null") and the commit titles
// of the release notes, which quote values such as "null" (#4313). Their headings and counts stay scanned.
const QUOTING_TEXT = "#messages, .release-changelog li";

// A value that leaked into the text (#4285): the visible text names `null`, `undefined`, `NaN` or `[object Object]`
// as a word of its own, outside QUOTING_TEXT (never scanned, even under `root`). `root` limits the scan to one element. Returns up to three "<word> in <element>" names, never the text around them.
export async function leakedValues(page, root = "body") {
  return page.evaluate(([rootSelector, quoting]) => {
    const word = /(?:^|[^\p{L}\p{N}_])(null|undefined|NaN|\[object Object\])(?![\p{L}\p{N}_])/u;
    const hits = [];
    const walker = document.createTreeWalker(document.querySelector(rootSelector) || document.body, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node && hits.length < 3; node = walker.nextNode()) {
      const parent = node.parentElement;
      const found = word.exec(node.textContent);
      if (!found || !parent || ["SCRIPT", "STYLE"].includes(parent.tagName) || parent.closest(quoting) || !parent.checkVisibility()) continue;
      hits.push(`${found[1]} in ${[parent.tagName.toLowerCase(), ...parent.classList].join(".")}`);
    }
    return hits.join(", ");
  }, [root, QUOTING_TEXT]);
}

// Opens candidate `index` with the other candidates closed, so the controls pressed and the element checked
// are its own. "ready", "shown", "absent", "empty", or "passed over" (an optional step's candidate without the control).
async function tryCandidate(page, step, index, capMs) {
  try {
    if (step.each) {
      await page.locator(step.each).evaluateAll((items) => items.forEach((item) => item.closest("details")?.removeAttribute("open")));
      await press(page, step.each, index);
    }
    for (const selector of step.opens || []) await press(page, selector);
  } catch (error) {
    // Any other step fails.
    if (error.name !== "TimeoutError" || !step.optional) throw error;
    return "passed over";
  }
  return waitReady(page, step, step.each ? Math.min(CANDIDATE_CAP_MS, capMs) : capMs);
}

// What the page shows instead of an optional step's element, named in its skip: the label of the first
// `saw` pair [label, selector] with a visible match, else the pair without a selector.
async function sawLabel(page, saw) {
  if (!saw) return "";
  const label = await page.evaluate((pairs) => pairs.find(([, selector]) => selector && [...document.querySelectorAll(selector)].some((node) => node.checkVisibility()))?.[0], saw).catch(() => null);
  return ` (${label ?? saw.find(([, selector]) => !selector)?.[0] ?? "nothing"})`;
}

// Why an optional step skipped. A step without `each` has the page as its one candidate: "none of 1" would
// read like a count of cards (#4348).
async function skipReason(page, step, count) {
  const found = step.each ? "none of " + count + " has it" : "not found";
  return found + (await sawLabel(page, step.saw));
}

// One step: { status: ok|fail|skip, ms (interaction to ready, of the candidate that passed), why }.
export async function runStep(page, { pre = [], post = [], ...step }, capMs = STEP_CAP_MS) {
  // After a restart the app reloads its data as each start sync ends, and a reload re-renders the view:
  // a step starts once no load runs, so it checks the cards it opens, not ones a reload replaces (2.1.25).
  await page.waitForFunction(settled, null, { timeout: SETTLE_MS, polling: 100 }).catch(() => null);
  const began = Date.now();
  try {
    for (const selector of pre) await press(page, selector);
    const { result, count, empty } = await tryCandidates(page, step, capMs, began);
    if (result) return result;
    // Nothing loaded and nothing empty: the data this step needs does not exist (info, not a failure).
    if (!empty) return { status: "skip", ms: 0, why: count ? "no stored data" : NO_SESSION };
    return step.optional ? { status: "skip", ms: 0, why: await skipReason(page, step, count) } : { status: "fail", ms: Date.now() - began, why: "missing or empty" };
  } catch (error) {
    return { status: "fail", ms: Date.now() - began, why: error.name === "TimeoutError" ? "control missing" : error.message.split("\n")[0] };
  } finally {
    for (const selector of post) await press(page, selector).catch(() => null);
  }
}

// A step newer than the running release is not checked (#3886): a checkout at the deployed APP_VERSION
// (see requireDeployedCheckout) may be ahead of the release by features whose steps already exist.
// Without a readable version every step runs.
// The skip outcome for such a step, else null (the step runs).
export function releaseSkip(step, running) {
  if (!step.since || !running) return null;
  const parts = (version) => version.split(".").map(Number);
  const [have, need] = [parts(running), parts(step.since)];
  for (let index = 0; index < Math.max(have.length, need.length); index += 1) {
    const diff = (have[index] || 0) - (need[index] || 0);
    if (diff) return diff > 0 ? null : { status: "skip", ms: 0, why: `not in ${running}`, release: true };
  }
  return null;
}

// The running release, from the diagnostics the logged-in walk may read; null when unreadable.
async function runningVersion(page) {
  const version = await page.request.get("/api/diagnostics").then((response) => (response.ok() ? response.json() : null)).then((report) => report?.app?.version).catch(() => null);
  return typeof version === "string" && /^\d+(\.\d+){1,3}$/.test(version) ? version : null;
}

// The walk's steps match the checkout it runs from, so a checkout that is not the deployed release would
// report FAILs for UI production does not have yet (#4263). APP_VERSION of the checkout's server.py.
export function checkoutVersion(source = fs.readFileSync(path.join(ROOT, "server.py"), "utf8")) {
  return /^APP_VERSION = "(\d+(?:\.\d+){1,3})"/m.exec(source)?.[1] ?? null;
}

// The stop text when both versions are known and differ, else null (an unreadable version does not stop the walk).
export function versionMismatch(deployed, checkout) {
  if (!deployed || !checkout || deployed === checkout) return null;
  return `walk checkout ${checkout} does not match deployed ${deployed}; run from the release commit`;
}

// Logs out and stops the walk before its first step when the checkout is not the deployed release.
export async function requireDeployedCheckout(page, deployed) {
  const mismatch = versionMismatch(deployed, checkoutVersion());
  if (!mismatch) return;
  await logout(page);
  throw Object.assign(new Error(mismatch), { stopText: mismatch });
}

// A step that passed in the previous walk and skips now runs once more after RETRY_WAIT_MS: right after a
// deploy its data may still be loading (2.1.50). Skipped twice stays the compare FAIL (#3540).
export const RETRY_WAIT_MS = 20000;
export async function retriedStep(run, before, wait) {
  const first = await run();
  if (first.status !== "skip" || first.release || before?.status !== "ok") return first;
  await wait(RETRY_WAIT_MS);
  return { ...(await run()), retried: first.why };
}

// Login through the login dialog and logout with the CSRF token; ui_explore.mjs uses the same two.
export async function login(page, password) {
  await page.goto("/");
  await page.getByLabel("Passwort", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Anmelden" }).click();
  await page.locator("#appShell").waitFor({ state: "visible", timeout: 30000 });
}

export async function logout(page) {
  return page.evaluate(async () => {
    const token = document.cookie.split("; ").find((item) => item.startsWith("ic_csrf="))?.slice(8) || "";
    const response = await fetch("/api/logout", { method: "POST", headers: { "X-CSRF-Token": decodeURIComponent(token), "Content-Type": "application/json" }, body: "{}" });
    return response.status;
  });
}

async function walk({ chromium, url, password, outDir, earlier = {} }) {
  const result = { measure: LOAD_MEASURE, loadMs: {}, notReady: {}, errors: {}, steps: {}, marks: null, logout: {} };
  const browser = await chromium.launch();
  // Where the walk is, for the stop line of an error that ends it.
  let stage = "";
  try {
    for (const [name, viewport] of Object.entries(WIDTHS)) {
      stage = `${name} login`;
      const context = await browser.newContext({ baseURL: url, viewport });
      const page = await context.newPage();
      const pause = (ms) => page.waitForTimeout(ms);
      const errors = [];
      page.on("console", (message) => message.type() === "error" && errors.push("console"));
      page.on("pageerror", () => errors.push("page"));
      page.on("response", (response) => response.status() >= 500 && errors.push(`http ${response.status()}`));
      // Paths only (no query or body) of requests still open when a view is ready; the event stream stays open by design.
      const open = new Map();
      page.on("request", (request) => {
        const key = requestKey(request.method(), request.url(), new URL(url).origin);
        if (key) open.set(request, key);
      });
      for (const event of ["requestfinished", "requestfailed"]) page.on(event, (request) => open.delete(request));
      await login(page, password);
      // Every error counts against a step: login, a view, or the rest.
      result.errors[`${name} login`] = errors.length;
      result.version ??= await runningVersion(page);
      await requireDeployedCheckout(page, result.version);
      let counted = errors.length;
      const shot = async (label) => writeFresh(outDir, `${name}-${label}.png`, await page.screenshot({ fullPage: false }));
      for (const route of VIEWS) {
        stage = `${name} view ${route}`;
        const view = await rendered(page, route, open);
        result.loadMs[`${name} ${route}`] = view.ms;
        if (view.capped) result.notReady[`${name} ${route}`] = view.open;
        await shot(route);
        for (const step of STEPS.filter((item) => item.view === route)) {
          const key = `${name} ${step.name}`;
          stage = `${name} step ${step.name}`;
          const run = async () => releaseSkip(step, result.version) ?? runStep(page, step);
          result.steps[key] = { ...(await retriedStep(run, earlier[key], pause)), covers: step.covers };
        }
        result.errors[`${name} ${route}`] = errors.length - counted;
        counted = errors.length;
      }
      stage = `${name} logout`;
      result.marks ??= releaseMarks(await (await page.request.get("/service-worker.js")).text(), await (await page.request.get("/")).text());
      result.logout[name] = await logout(page);
      result.errors[`${name} other`] = errors.length - counted;
      await context.close();
    }
  } catch (error) {
    throw stoppedAt(error, stage);
  } finally {
    await browser.close();
  }
  return result;
}

const STEP_LINE = {
  ok: (key, step) => `ok ${key} ${step.ms} ms`,
  skip: (key, step) => `info ${key} skipped: ${step.why}`,
  fail: (key, step) => `FAIL ${key} ${step.ms} ms, ${step.why} (covers ${step.covers})`,
};

function stepLines(key, step) {
  const line = STEP_LINE[step.status](key, step);
  return step.retried ? [`info ${key} retried once after ${RETRY_WAIT_MS / 1000} s: first skipped (${step.retried})`, line] : [line];
}

export function reportLines(result) {
  const lines = [];
  for (const [key, ms] of Object.entries(result.loadMs)) {
    const errors = result.errors[key];
    lines.push(errors ? `FAIL ${key} ${ms} ms, ${errors} error(s)` : `ok ${key} ${ms} ms`);
  }
  for (const [key, errors] of Object.entries(result.errors)) {
    if (errors && !(key in result.loadMs)) lines.push(`FAIL ${key} ${errors} error(s)`);
  }
  for (const [key, requests] of Object.entries(result.notReady || {})) {
    lines.push(`info ${key} not ready within 15 s; still loading: ${requests.join(", ") || "only a loading marker"}`);
  }
  for (const [key, step] of Object.entries(result.steps || {})) lines.push(...stepLines(key, step));
  lines.push(`info service-worker cache ${result.marks?.cache || "missing"}, ${result.marks?.assetVersions.length || 0} asset versions`);
  for (const [name, status] of Object.entries(result.logout || {})) lines.push(`${status === 200 ? "ok" : "FAIL"} logout ${name} ${status}`);
  return lines;
}

async function main() {
  const { values } = parseArgs({
    options: { url: { type: "string" }, "url-file": { type: "string" }, "password-file": { type: "string" }, "out-dir": { type: "string" }, compare: { type: "string" } },
  });
  let url;
  let outDir;
  let password;
  let readingSecret = false;
  try {
    if (!values["password-file"] || !values["out-dir"]) throw new Error("--url or --url-file, --password-file and --out-dir are required");
    url = appUrl(values);
    outDir = scratchPath(values["out-dir"]);
    readingSecret = true;
    password = fs.readFileSync(secretPath(values["password-file"]), "utf8").trim();
    if (!password) throw new Error(SECRET_MISSING);
  } catch (error) {
    // A file-system error names a path; never print it.
    const fsError = readingSecret ? SECRET_MISSING : "cannot use the out-dir";
    console.log(`FAIL ${error.syscall ? fsError : error.message}`);
    return 2;
  }
  try {
    fs.mkdirSync(outDir, { recursive: true });
  } catch {
    console.log("FAIL cannot create the out-dir");
    return 2;
  }
  let previous = null;
  let expected = values.compare;
  try {
    if (values.compare) {
      expected = previousWalkPath(values.compare);
      previous = JSON.parse(fs.readFileSync(expected, "utf8"));
    }
  } catch {
    // The error text could quote the file's content; never print it.
    console.log(`FAIL cannot read the previous walk at ${expected} (its out-dir or ui-walk.json)`);
    return 2;
  }
  const { chromium } = await import("@playwright/test");
  let result;
  try {
    result = await walk({ chromium, url, password, outDir, earlier: previous?.steps });
  } catch (error) {
    console.log(stopLine(error, `walk stopped (${error.name})`));
    return 2;
  }
  try {
    writeFresh(outDir, "ui-walk.json", JSON.stringify(result, null, 2));
  } catch (error) {
    console.log(stopLine(error, `cannot write the walk result (${error.code})`));
    return 2;
  }
  const lines = [...reportLines(result), ...compareLines(result, previous)];
  for (const line of lines) console.log(line);
  return lines.some((line) => line.startsWith("FAIL")) ? 1 : 0;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  process.exitCode = await main();
}
