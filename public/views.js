function localDateKey(value) {
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.valueOf())) return "";
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function timezoneDateKey(timeZone, instant = new Date()) {
  if (!timeZone) return localDateKey(instant);
  try {
    const parts = new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(instant);
    const values = Object.fromEntries(parts.filter((part) => part.type !== "literal").map((part) => [part.type, part.value]));
    return `${values.year}-${values.month}-${values.day}`;
  } catch {
    return localDateKey(instant);
  }
}

function dateFromKey(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value || ""));
  return match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : new Date(Number.NaN);
}

function addDateKey(value, days) {
  const date = dateFromKey(value);
  if (Number.isNaN(date.valueOf())) return "";
  date.setDate(date.getDate() + days);
  return localDateKey(date);
}

function renderMoreSegments(segment) {
  const selected = AppNavigation.moreSegments.includes(segment) ? segment : "connections";
  document.querySelectorAll("[data-more-segment-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.moreSegmentPanel !== selected;
  });
  if (selected === "operations") loadReleaseChangelog();
  document.querySelectorAll("[data-more-segment]").forEach((link) => {
    const active = link.dataset.moreSegment === selected;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
    if (active) centerInScroller(link);
  });
}

// The one-row area bar scrolls sideways: the active area stays in view.
function centerInScroller(link) {
  const bar = link.parentElement;
  if (!bar || bar.scrollWidth <= bar.clientWidth) return;
  bar.scrollLeft = link.offsetLeft - (bar.clientWidth - link.offsetWidth) / 2;
}

globalThis.AppViews = Object.freeze({ renderMoreSegments });
function populateProfileTimezone(field, value) {
  if (value && ![...field.options].some((option) => option.value === value)) field.append(new Option(`${value} (gespeichert)`, value));
  field.value = value || "";
}

function populateProfileField(form, key, value) {
  const field = form.elements[key];
  if (!field) return;
  if (key === "timezone" && field.tagName === "SELECT") return populateProfileTimezone(field, value);
  field.value = value || "";
}

const PROFILE_SUMMARY_EMPTY = "Noch nicht ausgefüllt";
const PROFILE_SUMMARY_GOALS_LENGTH = 40;

function profileGoalsLine(goals) {
  const line = String(goals || "").trim().split("\n")[0].trim();
  return line.length > PROFILE_SUMMARY_GOALS_LENGTH ? `${line.slice(0, PROFILE_SUMMARY_GOALS_LENGTH - 1).trimEnd()}…` : line;
}

// The sleep target in the app's duration style ("7 h 30 min", not 7,5 h), empty without one.
function profileSleepTarget(hours) {
  const text = AppFormat.duration(Number(hours) * 3600);
  return Number(hours) > 0 && text ? `Schlafziel ${text}` : "";
}

// One line per profile section: what the athlete finds inside before opening it.
function profileSummaries(profile) {
  const lines = {
    profileSummary: [profile.name, profile.timezone, profileSleepTarget(profile.sleep_target_hours), profileGoalsLine(profile.coaching_style)],
    profileGoalsSummary: [profileGoalsLine(profile.goals)],
  };
  return Object.fromEntries(Object.entries(lines).map(([id, parts]) => [id, parts.filter(Boolean).join(" · ") || PROFILE_SUMMARY_EMPTY]));
}

function renderProfileSummary(profile) {
  for (const [id, text] of Object.entries(profileSummaries(profile))) {
    const node = document.getElementById(id);
    if (node) node.textContent = text;
  }
}

function renderProfile(profile) {
  setDirtyIndicator("profileDirtyIndicator", state.profileDirty);
  if (state.profileDirty) return;
  const form = $("#profileForm");
  for (const [key, value] of Object.entries(profile)) populateProfileField(form, key, value);
  if (form.elements.coaching_style?.value === "Supportive, direct, and evidence-aware") form.elements.coaching_style.value = "Unterstützend, direkt und evidenzbasiert";
  state.profileBaseline = profileFormValues(form);
  renderProfileSummary(profile);
}

function renderAppVersion(app = {}) {
  const settingsVersionNode = $("#settingsAppVersion");
  if (settingsVersionNode) settingsVersionNode.textContent = app.version ? `v${app.version}` : "unbekannt";
}

// Pure (#2899): one release's commit subjects as "Neu" (feat), "Behoben" (fix) and the rest, each
// as "scope: subject" without its type and pull request number.
// A performance change to the app is noticeable ("Verbessert"); one to the tooling is not.
function releaseChangeGroups(commits) {
  const groups = { feat: [], perf: [], fix: [], other: [] };
  for (const subject of commits || []) {
    const match = /^([a-z]+)(?:\(([^)]*)\))?!?: (.+?)(?: \(#\d+\))?$/.exec(String(subject));
    const text = match ? [match[2], match[3]].filter(Boolean).join(": ") : String(subject);
    const kind = match?.[1] === "perf" && /^(hooks|tooling|ci|e2e|build|scripts)$/.test(match[2] || "") ? "other" : match?.[1];
    (["feat", "perf", "fix"].includes(kind) ? groups[kind] : groups.other).push(text);
  }
  return groups;
}

function releaseChangeList(release) {
  const groups = releaseChangeGroups(release.commits);
  const list = (items) => h("ul", null, items.map((text) => h("li", null, text)));
  return [
    ...[["feat", "Neu"], ["perf", "Verbessert"], ["fix", "Behoben"]].filter(([key]) => groups[key].length).flatMap(([key, label]) => [h("h4", null, label), list(groups[key])]),
    groups.other.length ? h("details", "release-technical", h("summary", null, `Technik (${groups.other.length})`), list(groups.other)) : null,
  ];
}

// The image carries the commit changelog of every release (#2899). It is read from this server once,
// when Betrieb & Diagnose opens; a build without it keeps the plain version line.
let releaseChangelogRequest = null;
function loadReleaseChangelog() {
  releaseChangelogRequest ||= fetch("/changelog.json", { cache: "no-cache", credentials: "same-origin" })
    .then((response) => (response.ok && /json/.test(response.headers.get("content-type") || "") ? response.json() : null))
    .catch(() => null)
    // A failed or missing read is tried again the next time the area opens.
    .then((data) => { if (!renderReleaseChangelog(data?.releases)) releaseChangelogRequest = null; });
}

function renderReleaseChangelog(releases) {
  const line = $("#settingsAppVersion")?.closest(".settings-app-version");
  if (!line || !Array.isArray(releases) || !releases.length) return false;
  // Only releases with Changelog lines (#3981) are listed; a newest one without them shows the last with (#4175).
  const [current, ...older] = releases.filter((release) => release.commits?.length);
  const label = (release) => (release.version ? `Version ${release.version}` : `Seit ${release.after}`);
  const heading = !current || (current === releases[0] && current.version) ? null : h("h4", null, label(current));
  const changelog = h("details", { className: "release-changelog", open: true },
    h("summary", null, ...line.childNodes, " · Änderungen"),
    ...(current ? [heading, releaseChangeList(current)] : [h("p", null, "Keine Änderungen vermerkt")]),
    older.length ? h("details", null, h("summary", null, `Frühere Versionen (${older.length})`),
      older.map((release) => h("details", null, h("summary", null, label(release)), releaseChangeList(release)))) : null);
  line.replaceWith(changelog);
  return true;
}

function intervalsConnectionState(data, configured) {
  return data.intervals || {
    configured: Boolean(configured.intervals),
    state: configured.intervals ? "configured" : "not_configured",
  };
}

function intervalsConnectionDetail(intervals) {
  if (!intervals.configured) return "API-Schlüssel nicht eingerichtet";
  if (intervals.state === "error") return intervals.last_error || "Letzter Abruf fehlgeschlagen";
  if (intervals.state === "configured") return "Nicht geprüft";
  if (!intervals.last_used_at) return "Noch kein Abruf durchgeführt";
  return "Letzte Aktualisierung: " + formatTime(intervals.last_used_at);
}

function renderIntervalsConnection(data, configured) {
  const intervals = intervalsConnectionState(data, configured);
  setConnectionChip("#intervalsConnectionStatus", intervalsConnectionKind(intervals));
  const detail = $("#intervalsConnectionDetail");
  if (detail) {
    detail.classList.toggle("error", intervals.state === "error");
    detail.textContent = intervalsConnectionDetail(intervals);
  }
}

function updateUnfocusedInput(selector, value) {
  const input = $(selector);
  if (input && document.activeElement !== input) input.value = value;
}

function renderSettingsSyncDayInputs(data) {
  updateUnfocusedInput("#garminSyncDays", data.sync_settings?.garmin_days || 84);
}

function renderSettingsInputs(data) {
  renderSettingsSyncDayInputs(data);
}

function renderIntervalsSyncControls(configured) {
  setProviderSetupHint("#intervalsSetupHint", Boolean(configured.intervals));
}

function renderGarminSyncControl(data) {
  const garminConfigured = Boolean(data.garmin?.configured);
  setProviderSetupHint("#garminSetupHint", garminConfigured);
  const button = $("#garminSyncButton");
  if (!button) return;
  const running = Boolean(data.garmin_sync?.running || state.localSync.garmin);
  const fullRunning = Boolean(data.provider_resync?.garmin?.running || state.localSync.garminFull);
  button.disabled = running || fullRunning || !garminConfigured;
  button.textContent = running ? "Synchronisierung läuft…" : "Garmin synchronisieren";
  renderGarminFullResync(data);
}

function setProviderSetupHint(selector, configured) {
  const hint = $(selector);
  if (hint) hint.hidden = Boolean(configured);
}

function renderSettingsSyncControls(data, configured) {
  renderIntervalsSyncControls(configured);
  renderGarminSyncControl(data);
}

function garminDetailText(garmin) {
  if (garmin.last_sync_at) return `Letzter Abruf: ${formatTime(garmin.last_sync_at)}`;
  if (garmin.source === "fixture") return "Testdatei ist konfiguriert; synchronisiere sie mit dem Button.";
  return "Noch kein Garmin-Abruf durchgeführt.";
}

function renderUnavailableGarmin(garmin, status, detail, button) {
  const unavailable = !garmin?.available;
  if (!unavailable && garmin.configured) return false;
  // An unset card is named by its chip alone (#3936 M-03).
  status.textContent = unavailable ? "Garmin nicht verfügbar" : "";
  detail.textContent = "";
  button.disabled = true;
  return true;
}

function renderGarminKeyHint(garmin) {
  const node = $("#garminKeyHint");
  if (!node) return;
  const hint = garminKeyHint(garmin);
  node.textContent = hint.text;
  node.hidden = !hint.text;
  node.classList.toggle("error", hint.urgent);
}

function renderGarmin(garmin) {
  const status = $("#garminStatus");
  const detail = $("#garminDetail");
  const button = $("#garminSyncButton");
  if (!status || !detail || !button) return;
  renderGarminKeyHint(garmin);
  const fullResync = state.data?.provider_resync?.garmin || {};
  const fullRunning = Boolean(fullResync.running || state.localSync.garminFull);
  button.disabled = Boolean(state.data?.garmin_sync?.running || fullRunning);
  const unavailable = renderUnavailableGarmin(garmin, status, detail, button);
  renderGarminFullResync(state.data, garmin);
  if (unavailable) return;
  if (garmin.source === "fixture") status.textContent = "Lokale Garmin-Testdaten aktiv";
  else if (garmin.last_error) status.textContent = "Mit Fehlern synchronisiert";
  else status.textContent = "Optionaler Direktabruf aktiv";
  detail.textContent = garminDetailText(garmin);
}

function renderGarminConnection(data) {
  const garmin = data.garmin || {};
  setConnectionChip("#garminConnectionStatus", garminConnectionKind(garmin));
  const lines = $("#garminSourceLines");
  if (!lines) return;
  const sdkConnected = Boolean(data.credentials?.garmin_connection?.connected ?? data.credentials?.garmin_connected);
  lines.replaceChildren(...garminSourceLines(garmin, sdkConnected).map((line) => {
    const item = document.createElement("li");
    item.textContent = `${line.label}: ${line.text}`;
    return item;
  }));
}

function renderSettings(data) {
  const configured = data.configured || {};
  renderIntervalsConnection(data, configured);
  renderGarminConnection(data);
  renderWahooConnection(data);
  renderSettingsInputs(data);
  renderSettingsSyncControls(data, configured);
  void renderNotificationStatus();
  renderProviderAttention(data);
  renderConnectionsSyncProgress(data);
  renderProviderFreshness(data);
  renderProviderCredentials(data);
}
