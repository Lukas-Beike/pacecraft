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

function plannedEventDate(event) {
  return String(event?.starts_at_local || event?.started_at_local || event?.date || "").slice(0, 10);
}

function weatherIcon(code) {
  const number = Number(code);
  if (!Number.isFinite(number)) return "🌡️";
  const exact = { 0: "☀️", 1: "🌤️", 2: "⛅", 3: "☁️", 45: "🌫️", 48: "🌫️", 75: "❄️" };
  if (exact[number]) return exact[number];
  const range = [
    [51, 57, "🌦️"], [61, 67, "🌧️"], [71, 74, "🌨️"], [76, 77, "🌨️"],
    [80, 80, "🌦️"], [81, 82, "🌧️"], [85, 86, "🌨️"], [95, Number.POSITIVE_INFINITY, "⛈️"],
  ].find(([minimum, maximum]) => number >= minimum && number <= maximum);
  return range?.[2] || "🌤️";
}

function weatherIconFor(item) {
  return item?.icon || weatherIcon(item?.weather_code);
}

function weatherNumber(value, suffix = "") {
  const number = Number(value);
  return Number.isFinite(number) ? `${AppFormat.number(Math.round(number), { digits: 0 })}${suffix}` : "–";
}

function weatherDirection(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "";
  return ["N", "NO", "O", "SO", "S", "SW", "W", "NW"][Math.round(number / 45) % 8];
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

function renderPlanSegments(segment) {
  const selected = AppNavigation.planSegments.includes(segment) ? segment : AppNavigation.planSegments[0];
  document.querySelectorAll("[data-plan-segment-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.planSegmentPanel !== selected;
  });
  document.querySelectorAll("[data-plan-segment]").forEach((link) => {
    const active = link.dataset.planSegment === selected;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
}

globalThis.AppViews = Object.freeze({ renderMoreSegments, renderPlanSegments });
function populateProfileSports(form, value) {
  const selectedSports = new Set(String(value || "").split(",").map((item) => item.trim()).filter(Boolean));
  form.querySelectorAll('input[name="sports"]').forEach((box) => { box.checked = selectedSports.has(box.value); });
}

function populateProfileTimezone(field, value) {
  if (value && ![...field.options].some((option) => option.value === value)) field.append(new Option(`${value} (gespeichert)`, value));
  field.value = value || "";
}

function populateProfileField(form, key, value) {
  if (key === "sports") return populateProfileSports(form, value);
  const field = form.elements[key];
  if (!field) return;
  if (key === "timezone" && field.tagName === "SELECT") return populateProfileTimezone(field, value);
  field.value = value || "";
}

const PROFILE_SPORT_LABELS = { Cycling: "Radfahren", Running: "Laufen", Swimming: "Schwimmen", Strength: "Kraft", WeightTraining: "Kraft", Ride: "Radfahren", VirtualRide: "Rad indoor", Run: "Laufen", Swim: "Schwimmen", Triathlon: "Triathlon", Other: "Andere", ride: "Radfahren", run: "Laufen", swim: "Schwimmen", strength: "Kraft", other: "Andere" };

function profileSportsLabel(sports) {
  return String(sports || "").split(",").map((item) => item.trim()).filter(Boolean)
    .map((item) => (Object.hasOwn(PROFILE_SPORT_LABELS, item) ? PROFILE_SPORT_LABELS[item] : item)).join(", ");
}

const PROFILE_TRAINING_MODEL_LABELS = { pyramidal: "Pyramidal", polarized: "Polarisiert", threshold: "Schwellenbetont", sweet_spot: "Sweet Spot" };
const PROFILE_SUMMARY_EMPTY = "Noch nicht ausgefüllt";
const PROFILE_SUMMARY_GOALS_LENGTH = 40;

function profileGoalsLine(goals) {
  const line = String(goals || "").trim().split("\n")[0].trim();
  return line.length > PROFILE_SUMMARY_GOALS_LENGTH ? `${line.slice(0, PROFILE_SUMMARY_GOALS_LENGTH - 1).trimEnd()}…` : line;
}

function profilePreferencesLine(profile) {
  const count = Object.entries(profile).filter(([key, value]) => key.startsWith("training_preferences") && String(value || "").trim()).length;
  if (!count) return "";
  return count === 1 ? "1 Präferenz" : `${count} Präferenzen`;
}

// One line per profile section: what the athlete finds inside before opening it.
function profileSummaries(profile) {
  const lines = {
    profileSummary: [profile.name, profileSportsLabel(profile.sports), profile.timezone, profile.weather_location],
    profileGoalsSummary: [profile.typical_weekly_volume, profileGoalsLine(profile.goals)],
    profileTrainingSummary: [PROFILE_TRAINING_MODEL_LABELS[profile.training_model], profilePreferencesLine(profile)],
    profileSourcesSummary: [profile.sleep_target_hours ? `Schlafziel ${String(profile.sleep_target_hours).replace(".", ",")} h` : "", profileGoalsLine(profile.coaching_style)],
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
  renderFirstThresholdEstimate(state.data?.first_threshold_estimate, profile);
  refreshThresholdBox();
  refreshThresholdOffers();
  setDirtyIndicator("profileDirtyIndicator", state.profileDirty);
  if (state.profileDirty) return;
  // Nothing unsaved: the Schwellen editor shows the values in effect again (#4524).
  globalThis.resetThresholdEdits?.();
  const form = $("#profileForm");
  for (const [key, value] of Object.entries(profile)) populateProfileField(form, key, value);
  if (form.elements.coaching_style?.value === "Supportive, direct, and evidence-aware") form.elements.coaching_style.value = "Unterstützend, direkt und evidenzbasiert";
  state.profileBaseline = profileFormValues(form);
  renderProfileSummary(profile);
  renderProfileEquipmentNote(profile.equipment);
}

// The profile no longer offers the free equipment text; what is stored stays, read-only, under Ausrüstung und
// Wartung so the athlete can carry it over (athlete decision, #3936 M-04). The Coach keeps reading it.
function renderProfileEquipmentNote(text) {
  const note = document.getElementById("profileEquipmentNote");
  const value = String(text || "").trim();
  if (!note) return;
  note.hidden = !value;
  document.getElementById("profileEquipmentText").textContent = value;
}

const FIRST_THRESHOLD_QUALITY_LABELS = { good: "gut", low: "niedrig" };

function firstThresholdEstimateText(estimate) {
  const percent = `${String(estimate.percent_lthr).replace(".", ",")} % LSHF`;
  const sessions = AppFormat.plural(estimate.sessions, "Einheit", "Einheiten");
  const quality = `Qualität ${FIRST_THRESHOLD_QUALITY_LABELS[estimate.quality] || estimate.quality}`;
  return ["DFA-α1", Number.isFinite(estimate.bpm) ? `${estimate.bpm} bpm` : null, percent, sessions, quality].filter(Boolean).join(" · ");
}

function renderFirstThresholdEstimate(estimate, profile = {}) {
  const box = document.getElementById("firstThresholdEstimate");
  if (!box) return;
  box.hidden = !estimate;
  if (estimate) {
    document.getElementById("firstThresholdEstimateText").textContent = firstThresholdEstimateText(estimate);
    box.dataset.percent = String(estimate.percent_lthr);
  }
  const stored = document.getElementById("firstThresholdStoredLabel");
  if (stored) stored.textContent = profile?.first_threshold_hr && profile.first_threshold_origin === "estimated" ? "LT1 Herzfrequenz (bpm, DFA-α1)" : "LT1 Herzfrequenz (bpm)";
  const percent = document.getElementById("firstThresholdPercent");
  if (percent) percent.textContent = firstThresholdPercentText(profile?.first_threshold_hr, state.data?.performance?.metrics?.run_threshold_hr_bpm?.value);
}

// Pure: the stored bpm as percent of today's run threshold HR, display only (#3915).
function firstThresholdPercentText(bpm, lthr) {
  const value = Number(bpm);
  const reference = Number(lthr);
  if (!bpm || !Number.isFinite(value) || !Number.isFinite(reference) || reference <= 0) return "";
  return `${String(Math.round((value / reference) * 1000) / 10).replace(".", ",")} % LSHF`;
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

function aiConnectionConfigurationDetail() { return "OpenAI nicht eingerichtet"; }

function aiConnectionErrorDetail(status) {
  const message = status.message || "OpenAI-Anfrage fehlgeschlagen.";
  const updated = status.updated_at ? " · " + formatTime(status.updated_at) : "";
  return message + updated;
}

function aiConnectionDetail(configured, status) {
  if (!configured) return aiConnectionConfigurationDetail();
  if (status.state === "error") return aiConnectionErrorDetail(status);
  if (status.state === "ok") return "Letzter erfolgreicher API-Aufruf: " + formatTime(status.updated_at);
  return "OpenAI Responses API";
}

function renderAiConnection(configured, status) {
  const activeError = status.state === "error";
  setConnectionChip("#openaiConnectionStatus", connectionKind({ configured, error: activeError }));
  const detail = $("#openaiConnectionDetail");
  if (detail) {
    detail.classList.toggle("error", Boolean(configured && activeError));
    detail.textContent = aiConnectionDetail(configured, status);
  }
}

// Before a first Claude request a configured key reads as not checked.
function renderClaudeConnection(configured, status) {
  setConnectionChip("#anthropicConnectionStatus", connectionKind({ configured, error: status.state === "error", unchecked: !status.state }));
}

function intervalsConnectionState(data, configured) {
  return data.intervals || {
    configured: Boolean(configured.intervals),
    state: configured.intervals ? "configured" : "not_configured",
  };
}

function intervalsConnectionDetail(intervals) {
  const librarySync = intervals.library_sync || {};
  if (!intervals.configured) return "API-Schlüssel nicht eingerichtet";
  if (intervals.state === "syncing") return "Intervals.icu wird synchronisiert.";
  if (intervals.state === "error") return intervals.last_error || "Letzter Export fehlgeschlagen";
  if (intervals.state === "configured") return "Nicht geprüft";
  const usedAt = intervals.last_used_at || librarySync.last_sync_at;
  if (!usedAt) return "Noch keine Synchronisierung durchgeführt";
  const updated = formatTime(usedAt);
  const libraryCount = Number(librarySync.state?.synced || 0);
  const counts = libraryCount ? " · " + libraryCount + " Bibliothekseinheiten" : "";
  return "Letzte Aktualisierung: " + updated + counts;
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

function weatherConnectionDetail(weather) {
  if (!weather.configured) return "Kein API-Schlüssel erforderlich · Standort im Profil hinterlegen";
  const location = [weather.location?.name, weather.location?.country].filter(Boolean).join(", ");
  const prefix = location ? "Standort: " + location + " · " : "";
  const fetched = weather.fetched_at ? "letzte Abfrage: " + formatTime(weather.fetched_at) : "Standort im Profil hinterlegen";
  return weather.loading ? prefix + "wird geladen" : prefix + fetched;
}

function renderWeatherConnection(weather) {
  setConnectionChip("#weatherConnectionStatus", connectionKind({ configured: weather.configured }));
  const detail = $("#weatherConnectionDetail");
  if (detail) detail.textContent = weatherConnectionDetail(weather);
  const button = $("#weatherSyncButton");
  if (button) {
    const running = Boolean(state.localSync.weather);
    button.disabled = !weather.configured || running;
    button.textContent = running ? "Wetter wird aktualisiert…" : "Wetter aktualisieren";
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
  const status = data.provider_status?.openai || {};
  renderAiConnection(configured.openai, status);
  renderClaudeConnection(Boolean(configured.anthropic), data.provider_status?.anthropic || {});
  renderIntervalsConnection(data, configured);
  renderGarminConnection(data);
  renderWeatherConnection(data.weather || {});
  renderWahooConnection(data);
  renderSettingsInputs(data);
  renderSettingsSyncControls(data, configured);
  void renderNotificationStatus();
  renderProviderAttention(data);
  renderConnectionsSyncProgress(data);
  renderProviderFreshness(data);
  renderProviderCredentials(data);
}
