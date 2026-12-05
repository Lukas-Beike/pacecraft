// Profile values as the form presents them; sports is the comma-joined multi-select.
let profileSaveInFlight = false;
function profileFormValues(form) {
  const values = Object.fromEntries(new FormData(form));
  values.sports = new FormData(form).getAll("sports").filter((value) => typeof value === "string").map((value) => value.trim()).filter(Boolean).join(", ");
  return values;
}

function profileSaveConfirmed(changed, saved) {
  return Object.keys(changed).every((key) => Object.hasOwn(saved, key) && typeof saved[key] === "string");
}

function profileFieldText(value) {
  return typeof value === "string" ? value : "";
}

// The adopted value reaches the open form even while it holds unsaved edits: only the run LT1
// input and its label change, every other edit stays.
function applyAdoptedFirstThreshold(result) {
  const form = $("#profileForm");
  delete thresholdEdits.run.lt1_hr;
  const input = $('#firstThresholdEditor [data-threshold-field="lt1_hr"]');
  if (input && zoneSport === "run") input.value = profileFieldText(result.profile?.first_threshold_hr);
  if (state.data) state.data = { ...state.data, profile: { ...state.data.profile, ...result.profile }, first_threshold_estimate: result.first_threshold_estimate };
  renderFirstThresholdStored(result.profile);
  if (state.profileDirty && form && state.profileBaseline) {
    state.profileDirty = Object.keys(determineChangedProfileFields(profileFormValues(form), state.profileBaseline)).length > 0 || Boolean(thresholdChanges());
    setDirtyIndicator("profileDirtyIndicator", state.profileDirty);
  }
}

// The Schwellen editor (#4524): LT1 and LT2 of each sport, saved with the profile from today. Edits
// wait per sport until the save, also while the other sport's page is shown.
let thresholdEdits = { run: {}, ride: {} };

function resetThresholdEdits() {
  thresholdEdits = { run: {}, ride: {} };
}

function paceInputText(seconds) {
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

// "4:28" or, from a phone's number pad without a colon, "428".
function paceInputSeconds(text) {
  const match = /^(\d{1,2}):?([0-5]\d)$/.exec(String(text).trim());
  return match ? Number(match[1]) * 60 + Number(match[2]) : Number.NaN;
}

// Pure: the values in effect as the editor shows them, by field.
function thresholdEditorValues(sport, rows = thresholdRows(sport)) {
  const whole = (value) => (value == null ? "" : String(Math.round(value)));
  return {
    lt1_hr: whole(rows.lt1.hr),
    lt2_hr: whole(rows.lt2.hr),
    lt2_pace: sport === "run" && rows.lt2.main != null ? paceInputText(rows.lt2.main) : "",
    ftp: sport === "ride" ? whole(rows.lt2.main) : "",
  };
}

function thresholdValue(field, text) {
  if (!text) return null;
  return field === "lt2_pace" ? paceInputSeconds(text) : Number(text);
}

// Pure: the changed values per sport as the profile save sends them (bpm, s/km, W), or null; an
// emptied LT1 clears it, another emptied value is no change.
function thresholdChanges(edits = thresholdEdits, shown = thresholdEditorValues) {
  const result = {};
  for (const [sport, fields] of Object.entries(edits)) {
    const before = shown(sport);
    const changed = {};
    for (const [field, raw] of Object.entries(fields)) {
      const text = String(raw).trim();
      if (text !== before[field] && (text || field === "lt1_hr")) changed[field] = thresholdValue(field, text);
    }
    if (Object.keys(changed).length) result[sport] = changed;
  }
  return Object.keys(result).length ? result : null;
}

const THRESHOLD_FIELDS = ["lt1_hr", "lt2_hr", "lt2_pace", "ftp"];

function recordThresholdEdit(event) {
  // Only the editor's own sport and field names are kept; no other key reaches the edits.
  const field = THRESHOLD_FIELDS.find((name) => name === event.target.dataset?.thresholdField);
  let edits = null;
  if (zoneSport === "run") edits = thresholdEdits.run;
  else if (zoneSport === "ride") edits = thresholdEdits.ride;
  if (field && edits) edits[field] = event.target.value;
}

// Opens the editor under the thresholds with the sport's fields, prefilled with its edits or the values in effect.
function openThresholdEditor(box) {
  const editor = $("#firstThresholdEditor");
  const shown = thresholdEditorValues(zoneSport);
  $("#thresholdEditorLegend").textContent = `Schwellen ${zoneSport === "ride" ? "Radfahren" : "Laufen"}`;
  // The other sport's field is hidden and disabled, so the form never checks it.
  for (const label of editor.querySelectorAll("[data-threshold-sport]")) {
    label.hidden = label.dataset.thresholdSport !== zoneSport;
    label.querySelector("input").disabled = label.hidden;
  }
  for (const input of editor.querySelectorAll("[data-threshold-field]")) {
    input.value = thresholdEdits[zoneSport][input.dataset.thresholdField] ?? shown[input.dataset.thresholdField];
  }
  // The share of LSHF belongs to the run LT1.
  if (zoneSport === "run") renderFirstThresholdStored(state.data?.profile);
  $("#firstThresholdPercent").hidden = zoneSport !== "run";
  $("#zoneEditor").hidden = true;
  editor.hidden = false;
  box.after(editor);
  editor.querySelector("input")?.focus();
}

// The LT1 estimate row and the LT1 offer (#4135) adopt the same way; the row names its window in weeks.
async function adoptFirstThresholdPercent(percent, button, weeks = null) {
  if (!Number.isFinite(percent) || button.disabled) return;
  const profile = state.data?.profile || {};
  const replacesMeasured = Boolean(profile.first_threshold_hr) && profile.first_threshold_origin === "measured";
  if (replacesMeasured && !(await requestConfirmation("Der gemessene Wert wird durch den Wert aus DFA-α1 ersetzt.", { title: "Gemessenen Wert ersetzen?", confirmLabel: "Ersetzen" }))) return;
  setSaving(button, true);
  try {
    const result = await api("/api/profile/first-threshold/adopt", { method: "POST", body: JSON.stringify({ percent_lthr: percent, ...(weeks ? { window_weeks: weeks } : {}), ...(replacesMeasured ? { replace_measured: true } : {}) }) });
    applyAdoptedFirstThreshold(result);
    invalidateContextPreview();
    const receipt = result.threshold_receipt;
    if (receipt?.text) showZoneReceipt(`DFA-α1: ${receipt.text}`, receipt.changes, receipt);
    // In Analyse the zone receipt is out of view; its undo stays in Zonen & Schwellen.
    if (!receipt?.text || !button.closest("#zoneSettings")) toast(result.adopted === false ? "Wert aus DFA-α1 ist bereits übernommen" : "Erste Schwelle übernommen");
    await load();
    if (receipt?.text) await loadZones();
  } catch (error) {
    toast(error.message, true);
    // A changed estimate answers 409: read it again so the rows and the offer show the new value (#4135).
    if (error.status === 409) {
      await globalThis.load?.(undefined, ["profile"]);
      await loadThresholdEstimates();
    }
  }
  finally { setSaving(button, false); }
}

function determineChangedProfileFields(formValues, baseline) {
  if (!baseline) {
    throw new Error("Das Profil wird noch geladen. Bitte kurz warten und erneut speichern.");
  }
  return Object.fromEntries(
    Object.entries(formValues).filter(([key, value]) => profileFieldText(value) !== profileFieldText(baseline[key]))
  );
}

async function saveProfile(event) {
  event.preventDefault();
  if (profileSaveInFlight) return;
  profileSaveInFlight = true;
  // The zone editor's save button sits in the same section list but submits its own form.
  const button = event.submitter || event.currentTarget.querySelector(".save-bar button[type=submit]");
  setSaving(button, true);
  const form = event.currentTarget;
  const generation = state.sessionGeneration;
  const submittedForm = JSON.stringify([...new FormData(form)]);
  try {
    const changed = determineChangedProfileFields(profileFormValues(form), state.profileBaseline);
    // The thresholds go with the profile in one save (#4524).
    const thresholds = thresholdChanges();
    const saved = await api("/api/profile", { method: "PUT", body: JSON.stringify(thresholds ? { ...changed, thresholds } : changed) });
    if (!profileSaveConfirmed(changed, saved)) {
      throw new Error("Die Profilbestätigung ist unvollständig. Der Entwurf bleibt erhalten.");
    }
    state.profileBaseline = { ...state.profileBaseline, ...changed };
    if (generation !== state.sessionGeneration) return;
    if (thresholds) {
      resetThresholdEdits();
      $("#firstThresholdEditor").hidden = true;
      const receipt = saved.threshold_receipt;
      if (receipt?.text) showZoneReceipt(receipt.text, receipt.changes, receipt);
    }
    state.profileDirty = JSON.stringify([...new FormData(form)]) !== submittedForm;
    setDirtyIndicator("profileDirtyIndicator", state.profileDirty);
    invalidateContextPreview();
    // The birth year and the sex decide the skinfold body fat and sites (#3099).
    if (Object.hasOwn(changed, "birth_year") || Object.hasOwn(changed, "sex")) resetSkinfolds();
    toast("Profil gespeichert");
    setSaving(button, false);
    await load();
    if (thresholds) await loadZones();
  } catch (error) {
    toast(error.message, true);
  } finally {
    profileSaveInFlight = false;
    setSaving(button, false);
  }
}

// Rejects when the backup fails so callers can report the error and keep their own state consistent.
async function downloadDatabaseBackup() {
  const button = $("#backupDownloadButton");
  if (button) button.disabled = true;
  try {
    const blob = await downloadRequest(
      "/api/privacy/backup",
      "Datenbank-Backup konnte nicht erstellt werden.",
      130_000,
    );
    const url = URL.createObjectURL(blob);
    h("a", { href: url, download: `pacecraft-database-${todayIso()}.backup` }).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast("Verschlüsseltes Backup heruntergeladen");
  } finally { if (button) button.disabled = false; }
}

async function restoreDatabaseBackup() {
  const input = $("#backupFileInput");
  const button = $("#backupRestoreButton");
  // A restore in flight holds the button and the file field; a second pick must not start another.
  if (button.disabled) return;
  const file = input?.files?.[0];
  // Without a file the button opens the file picker; choosing one continues here (#3936 M-05).
  if (!file) { input?.click?.(); return; }
  if (!await requestConfirmation("Das aktuelle Datenbank-Backup wird vorher gesichert und durch die ausgewählte Datei ersetzt.", { title: "Datenbank-Backup wiederherstellen?", danger: true, confirmLabel: "Wiederherstellen" })) return;
  setSaving(button, true);
  if (input) input.disabled = true;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 130_000);
  try {
    const generation = state.sessionGeneration;
    await globalThis.AppApi.request("/api/privacy/restore", {
      method: "POST", cache: "no-store", signal: controller.signal, timeoutMs: 130_000,
      headers: { "Content-Type": "application/octet-stream" }, body: file,
    }, () => { if (generation === state.sessionGeneration) showLogin(); });
    toast("Backup wiederhergestellt. Bitte erneut anmelden.");
    invalidateProviderChecks();
    showLogin();
  } catch (error) {
    toast(error?.name === "AbortError"
      ? "Die Bestätigung der Wiederherstellung fehlt. Der Server kann den Vorgang noch abschließen; bitte vor einem erneuten Versuch den Status prüfen."
      : error.message, true);
  } finally {
    clearTimeout(timeout);
    setSaving(button, false);
    if (input) input.disabled = false;
  }
}

// One select that saves on change: PUT /api/settings/<name> with the chosen value, then names the active option.
function saveSelectSetting({ currentTarget: select }, name, field, label) {
  return runAction(select, async () => {
    const task = select.dataset?.task ? { task: select.dataset.task } : {};
    await api(`/api/settings/${name}`, { method: "PUT", body: JSON.stringify({ [field]: select.value, ...task }) });
    return `${label}: ${select.options[select.selectedIndex].text}`;
  });
}

// Export and deletion run up to minutes: a second click starts nothing, and no deletion runs
// during an export. aria-disabled keeps the focused button focusable.
const privacyInFlight = { export: false, delete: false };
function setPrivacyButtonBusy(button, busy) {
  if (!button) return;
  for (const name of ["aria-busy", "aria-disabled"]) {
    if (busy) button.setAttribute(name, "true");
    else button.removeAttribute(name);
  }
}

async function downloadPrivacyExport() {
  if (privacyInFlight.export) return;
  const button = $("#privacyExportButton");
  privacyInFlight.export = true;
  setPrivacyButtonBusy(button, true);
  try {
    const blob = await downloadRequest(
      "/api/privacy/export",
      "Privacy-Export konnte nicht erstellt werden.",
      130_000,
    );
    const url = URL.createObjectURL(blob);
    h("a", { href: url, download: `pacecraft-export-${todayIso()}.zip` }).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast("Datenexport erstellt");
  } catch (error) { toast(error.message, true); } finally {
    privacyInFlight.export = false;
    setPrivacyButtonBusy(button, false);
  }
}

let gpsTracksState = { confirmation_text: "" };

function renderGpsTracks(gps) {
  gpsTracksState = gps;
  $("#gpsTracksToggle").checked = Boolean(gps.enabled);
  const button = $("#gpsTracksDeleteButton");
  button.hidden = gps.enabled || !gps.stored_tracks;
  button.textContent = `GPS-Spuren löschen (${gps.stored_tracks || 0})`;
}

// #2418: the switch takes clicks only once the latest load showed the stored
// state and no save is pending; a save renders its own confirmed result.
let gpsTracksLoad = 0;
let gpsTracksSaving = false;

async function loadGpsTracks() {
  if (gpsTracksSaving) return;
  const load = ++gpsTracksLoad;
  const toggle = $("#gpsTracksToggle");
  toggle.disabled = true;
  try {
    const gps = await api("/api/privacy/gps");
    if (load !== gpsTracksLoad) return;
    renderGpsTracks(gps);
    toggle.disabled = false;
  } catch (error) {
    if (load === gpsTracksLoad) toast(error.message, true);
  }
}

async function saveGpsTracks(event) {
  const toggle = event.currentTarget;
  gpsTracksSaving = true;
  toggle.disabled = true;
  try {
    renderGpsTracks(await api("/api/privacy/gps", { method: "POST", body: JSON.stringify({ enabled: toggle.checked }) }));
  } catch (error) {
    toggle.checked = Boolean(gpsTracksState.enabled);
    toast(error.message, true);
  } finally {
    gpsTracksSaving = false;
    toggle.disabled = false;
  }
}

async function deleteGpsTracks() {
  try {
    const expectedText = gpsTracksState.confirmation_text;
    if (!expectedText) throw new Error("Die Löschbestätigung ist derzeit nicht verfügbar.");
    const confirmation = await requestConfirmation(
      `Alle gespeicherten GPS-Spuren (${gpsTracksState.stored_tracks}) werden unwiderruflich lokal gelöscht. Streckenerkennung und Wetter am Ort nutzen sie nicht mehr. Die übrigen Aufzeichnungen bleiben.`,
      { title: "GPS-Spuren löschen?", inputLabel: "Bestätigungstext", expectedText, danger: true, confirmLabel: "Löschen" },
    );
    if (!confirmation) return;
    const button = $("#gpsTracksDeleteButton");
    setSaving(button, true);
    let result;
    try { result = await api("/api/privacy/gps/delete", { method: "POST", body: JSON.stringify({ confirm: confirmation }) }); } finally { setSaving(button, false); }
    renderGpsTracks(result);
    toast("GPS-Spuren gelöscht");
  } catch (error) { toast(error.message, true); }
}

// Files beside the database that the erasure could not remove.
function privacyDeleteLeftovers(result) {
  const copies = result.recovery_copies_failed
    ? ` ${result.recovery_copies_failed} Wiederherstellungskopie(n) im Datenordner konnten nicht gelöscht werden.`
    : "";
  const backups = result.automatic_backups_failed
    ? ` ${result.automatic_backups_failed} automatische Sicherung(en) konnten nicht gelöscht werden.`
    : "";
  const logs = result.log_files_failed ? " Die Server-Protokolldateien konnten nicht gelöscht werden." : "";
  return copies + backups + logs;
}

async function deletePrivacyData() {
  if (privacyInFlight.delete) return;
  if (privacyInFlight.export) { toast("Der Datenexport läuft noch.", true); return; }
  const button = $("#privacyDeleteButton");
  privacyInFlight.delete = true;
  setPrivacyButtonBusy(button, true);
  const release = () => { privacyInFlight.delete = false; setPrivacyButtonBusy(button, false); };
  try {
    const preview = await api("/api/privacy/delete/preview");
    const categories = (preview.categories || []).map((category) => `${category.label}: ${category.records || 0}`).join("\n");
    const scope = `Unwiderruflich lokal gelöscht werden:\n${categories}\n\n` +
      `${(preview.remote_untouched || []).join("\n")}\n\n` +
      `${preview.openai_conversation || "Eine vorhandene OpenAI-Konversation wird separat behandelt."}\n\n` +
      "Erstelle bei Bedarf vorher ein verschlüsseltes Backup oder einen Export. Dieser Schritt kann nicht rückgängig gemacht werden.";
    // The backend preview is the single source of the required text; fail closed without it.
    if (!preview.confirmation_text) throw new Error("Die Löschbestätigung ist derzeit nicht verfügbar.");
    const confirmation = await requestConfirmation(scope, {
      title: "Lokale Daten endgültig löschen?",
      inputLabel: "Bestätigungstext",
      expectedText: preview.confirmation_text,
      danger: true, confirmLabel: "Endgültig löschen",
      secondaryAction: { label: "Erst Backup erstellen", onClick: downloadDatabaseBackup },
    });
    if (!confirmation) return;
    const result = await api("/api/privacy/delete", { method: "POST", body: JSON.stringify({ confirm: confirmation }) });
    release();
    const notice = $("#privacyDeleteNotice");
    if (notice) {
      const problems = [];
      if (result.remote_delete_attempted && !result.remote_conversation_deleted) problems.push("die OpenAI-Konversation konnte remote nicht bestätigt gelöscht werden");
      if (result.wahoo_revoke_attempted && !result.wahoo_revoked) problems.push("der Wahoo-Zugriff konnte bei Wahoo nicht widerrufen werden (in den Wahoo-Kontoeinstellungen entfernen)");
      notice.hidden = !problems.length;
      notice.textContent = problems.length
        ? `Lokale Daten wurden gelöscht, aber ${problems.join(" und ")}. Prüfe den Anbieterstatus separat.`
        : "";
    }
    const resultNotice = $("#privacyDeleteResult");
    if (resultNotice) {
      const deleted = Object.entries(result.deleted_categories || {}).map(([category, count]) => `${category}: ${count}`).join(" · ");
      resultNotice.hidden = false;
      resultNotice.textContent = `Lokale Datenklassen gelöscht: ${deleted || "keine"}. Remote-Providerdaten bleiben unverändert.${privacyDeleteLeftovers(result)}`;
    }
    toast("Lokale Daten gelöscht");
    // Deleted records must neither stay on screen nor reach the session snapshot.
    clearStateSnapshot();
    void clearOutbox();
    rememberUnsentDraft(null);
    invalidateProviderChecks();
    void loadProviderChecks();
    // Loads that started before the deletion are dropped instead of rendered.
    state.loadSequence += 1;
    state.replaceDataOnLoad = true;
    state.loadedAreas.clear();
    await load();
  } catch (error) { toast(error.message, true); } finally { release(); }
}

// Local zones win over provider zones; the editor shows both and saves local values only.
const ZONE_METRIC_LABELS = {
  power: { threshold: "FTP (W)", limits: "Zonenobergrenzen (% der FTP)", key: "percent_limits" },
  heart_rate: { threshold: "Laktatschwellen-Herzfrequenz (LSHF, bpm)", limits: "Zonenobergrenzen (bpm)", key: "limits" },
  pace: { threshold: "", limits: "Zonenobergrenzen (% der Schwellenpace)", key: "percent_limits" },
};
// One page per sport with its zone kinds (#2262); the performance values name its thresholds.
const ZONE_SPORTS = {
  ride: { kinds: ["power", "heart_rate"], lt2: ["cycling_ftp_watts", "bike_threshold_hr_bpm"], maximum: "cycling_max_hr_bpm", power: "cycling_ftp_watts" },
  run: { kinds: ["pace", "heart_rate", "power"], lt2: ["run_threshold_pace_seconds_per_km", "run_threshold_hr_bpm"], maximum: "running_max_hr_bpm", power: "run_threshold_watts" },
  swim: { kinds: ["pace", "heart_rate"], lt2: [null, null], maximum: null, power: null },
};
const ZONE_KIND_TITLES = { power: "Leistungszonen", heart_rate: "Herzfrequenzzonen", pace: "Pacezonen" };
// The upper limit of the open top zone, as stored configurations end their lists.
const OPEN_ZONE_LIMIT = 999;
const POWER_ZONE_NAMES = ["Regeneration", "Grundlage", "Tempo", "Schwelle", "VO2max", "Anaerob", "Neuromuskulär"];
let zoneConfigurations = [];
let zoneEffective = [];
let zoneDefaults = {};
let zoneToday = "";
let zoneSport = "ride";
// Kept heart-rate zones a threshold change left for "Übernehmen", also one made over MCP (#4525),
// and those the receipt shown now already offers.
let zoneThresholdPreviews = [];
let receiptPreviewHashes = new Set();

function applyZoneData(result) {
  zoneThresholdPreviews = result.threshold_previews || [];
  zoneConfigurations = result.configurations || [];
  zoneEffective = result.effective || [];
  zoneDefaults = result.defaults || {};
  zoneToday = result.today || "";
}

async function loadZones() {
  try {
    const result = await api("/api/zones");
    applyZoneData(result);
    renderZoneOverview();
    // The estimates follow every change of the thresholds and zones.
    void loadThresholdEstimates();
    renderZoneWarnings(result.threshold_warnings);
    // The strip follows a save or removal at once, not only the next bootstrap.
    if (state.data) state.data.threshold_warnings = result.threshold_warnings ?? null;
    updateStatusSources({ thresholds: thresholdStatusItem(result.threshold_warnings) });
  } catch (error) {
    renderZoneWarnings(null);
    toast(error.message, true);
  }
}

const SDK_FAILURE_TEXT = {
  login_failed: "Garmin-Login fehlgeschlagen",
  mfa_required: "Garmin-Login braucht MFA",
  requests_failed: "Garmin-Abruf schlägt wiederholt fehl",
};

// Pure: one line per stale threshold with value, source and age (#1768).
function zoneWarningLine(item) {
  const unit = item.age_days === 1 ? "Tag" : "Tage";
  const age = item.age_days == null ? "" : ` · ${item.age_days} ${unit} alt`;
  const suffix = { expired: " – nicht mehr verwendet", sdk_failed: " – wird nicht aktualisiert" }[item.reason] || "";
  return `${item.label} ${item.value_text} · ${item.source_label}${age}${suffix}`;
}

function zoneWarningTitle(warnings) {
  const sdk = warnings.sdk_failure ? `${SDK_FAILURE_TEXT[warnings.sdk_failure.reason] || "Garmin-SDK ausgefallen"} · ` : "";
  return `${sdk}Schwellen prüfen und neue Werte hier lokal speichern`;
}

// Pure: the status strip notice for stale thresholds (#1768), or null.
function thresholdStatusItem(warnings) {
  const items = Array.isArray(warnings?.items) ? warnings.items : [];
  if (!items.length) return null;
  return {
    level: "warning",
    title: "Schwellenwerte prüfen",
    detail: items.length === 1 ? zoneWarningLine(items[0]) : `${items.length} Werte sind veraltet.`,
    action: { href: "#more/profile", label: "Prüfen" },
  };
}

// The closed section names the stale values; it no longer opens by itself (#2262).
function renderZoneSummary(warnings) {
  const node = $("#zoneSummary");
  if (!node) return;
  const count = Array.isArray(warnings?.items) ? warnings.items.length : 0;
  const noun = count === 1 ? "Wert" : "Werte";
  node.textContent = count ? `${count} ${noun} veraltet` : "";
  node.classList.toggle("is-warning", count > 0);
}

function renderZoneWarnings(warnings) {
  renderZoneSummary(warnings);
  const node = $("#zoneWarnings");
  if (!node) return;
  const items = Array.isArray(warnings?.items) ? warnings.items : [];
  node.hidden = !items.length;
  if (!items.length) {
    node.replaceChildren();
    return;
  }
  // Phrasing content only: <output> holds one line per threshold.
  node.replaceChildren(h("strong", null, zoneWarningTitle(warnings)), ...items.flatMap((item) => [h("br"), `• ${zoneWarningLine(item)}`]));
}

// Pure: the configuration in effect today for one sport, metric and environment, Garmin's
// zones for all sports included (the server picks it and names its key).
function zoneConfigurationFor(sport, metric, environment = null, configurations = zoneConfigurations, effective = zoneEffective) {
  const chosen = effective.find((item) => item.sport === sport && item.metric === metric && (item.environment || null) === environment);
  return chosen ? configurations.find((item) => item.key === chosen.key) || null : null;
}

// Pure: the standard zones that apply without a configuration, as a read-only item once the
// threshold they are a share of is known (#3936 M-01); null otherwise. The standard limits leave the
// open top zone out, so it is added as stored configurations carry it.
function defaultZoneItem(sport, metric, defaults = zoneDefaults, metricValue = zoneMetricValue) {
  const limits = defaults[metric];
  const spec = ZONE_SPORTS[sport];
  if (!limits?.length || !spec) return null;
  const threshold = { power: metricValue(spec.power), heart_rate: metricValue(spec.lt2[1]), pace: metricValue(spec.lt2[0]) }[metric];
  if (!threshold) return null;
  return { sport, metric, source: "default", label: "Standardzonen", threshold: metric === "pace" ? null : threshold, percent_limits: [...limits, OPEN_ZONE_LIMIT], percent_basis: "threshold" };
}

function zoneLimitsOf(item) {
  return item[ZONE_METRIC_LABELS[item.metric].key] || item.limits || item.percent_limits || [];
}

function zoneLimitsText(item) {
  return zoneLimitsOf(item).join(", ");
}

function zoneMetricValue(key, metrics = state.data?.performance?.metrics) {
  const value = key ? Number(metrics?.[key]?.value) : Number.NaN;
  return Number.isFinite(value) && value > 0 ? value : null;
}

// Pure: a zone's upper limit in its unit (W, bpm, s/km), or null.
function zoneLimitValue(item, limit, thresholdPace) {
  const value = Number(limit);
  if (!Number.isFinite(value) || value <= 0) return null;
  if (item.metric === "pace") return thresholdPace ? thresholdPace * 100 / value : null;
  if (item.metric === "heart_rate" && item.limits) return value;
  const base = item.percent_basis === "maximum" ? item.maximum : item.threshold;
  return Number(base) > 0 ? Number(base) * value / 100 : null;
}

function zoneValueText(metric, value) {
  if (value == null) return "—";
  if (metric === "pace") return formatPace(value).replace(" /km", "");
  return `${Math.round(value)}${metric === "power" ? " W" : ""}`;
}

// Pure: the rows of one zone kind. The stored limits end with the open top zone, so each limit
// is one zone; a limit without a value to convert (no threshold pace) is shown as its percent.
function zoneRows(item, thresholdPace = null) {
  const limits = zoneLimitsOf(item);
  const percent = !(item.metric === "heart_rate" && item.limits);
  const pace = item.metric === "pace";
  const text = (index, step = 0) => {
    const value = zoneLimitValue(item, limits[index], thresholdPace);
    if (value == null) return percent ? `${AppFormat.number(limits[index])} %` : "—";
    return zoneValueText(item.metric, pace ? value : value + step);
  };
  const last = limits.length - 1;
  return limits.map((limit, index) => {
    const label = item.metric === "power" ? POWER_ZONE_NAMES[index] : null;
    const name = label ? `Z${index + 1} ${label}` : `Z${index + 1}`;
    const share = percent && index < last && zoneLimitValue(item, limit, thresholdPace) != null ? ` · ${AppFormat.number(limit)} %` : "";
    return { zone: `Z${Math.min(index + 1, 5)}`, name, range: zoneRange(item, index, last, text) + share };
  });
}

// The range of one zone: pace zones run from slower to faster, the others from low to high.
function zoneRange(item, index, last, text) {
  if (item.metric === "pace") {
    if (index === 0) return `langsamer als ${text(0)}`;
    if (index === last) return `schneller als ${text(index - 1)}`;
    return `${text(index - 1)}–${text(index)}`;
  }
  if (index === 0) return `bis ${text(0)}`;
  if (index === last) {
    const maximum = item.metric === "heart_rate" && item.maximum ? ` · max ${Math.round(item.maximum)}` : "";
    return `ab ${text(index - 1, 1)}${maximum}`;
  }
  return `${text(index - 1, 1).replace(/ W$/, "")}–${text(index)}`;
}

function zoneSourceText(item) {
  if (item.source === "default") return item.label;
  if (item.source === "local") return "Lokal gespeichert";
  // The configuration names its provider; the source key stands in without a label.
  const provider = item.label || item.source;
  return item.sport == null ? `${provider}, gilt für alle Sportarten` : provider;
}

const THRESHOLD_ORIGINS = { measured: "gemessen", estimated: "aus der Herzfrequenzvariabilität", own_sessions: "aus eigenen Einheiten", fixed_share: "Standardwert" };

// Pure: LT1 and LT2 of a sport (#2262). LT2 comes from the performance values, LT1 from the
// performance thresholds (#2427); `origins` names where each row's values come from.
function thresholdRows(sport, metrics = state.data?.performance?.metrics || {}, thresholds = state.data?.performance?.thresholds || {}) {
  const spec = ZONE_SPORTS[sport];
  const metric = sport === "ride" ? "power" : "pace";
  const lt2 = { main: zoneMetricValue(spec.lt2[0], metrics), hr: zoneMetricValue(spec.lt2[1], metrics) };
  const values = thresholds.first_thresholds?.[sport] || {};
  const lt1 = { main: (metric === "power" ? values.watts : values.pace_seconds_per_km) ?? null, hr: values.hr_bpm ?? null };
  const sources = [metrics[spec.lt2[0]], metrics[spec.lt2[1]]].filter((item) => item?.value != null);
  const lt1Origins = [["Herzfrequenz", values.hr_origin], [metric === "power" ? "Leistung" : "Pace", metric === "power" ? values.power_origin : values.pace_origin]]
    .filter(([, origin]) => THRESHOLD_ORIGINS[origin]).map(([name, origin]) => `${name} ${THRESHOLD_ORIGINS[origin]}`);
  return {
    metric,
    lt1,
    lt2,
    origins: { lt1: lt1Origins.join(" · ") || null, lt2: lt2Origin(metric, metrics, spec) },
    validFrom: sources.map((item) => String(item.observed_at || "")).filter(Boolean).sort((a, b) => a.localeCompare(b)).at(-1) || null,
  };
}

// One provider names the row; providers that differ per value are named per value.
function lt2Origin(metric, metrics, spec) {
  const named = [[metric === "power" ? "Leistung" : "Pace", metrics[spec.lt2[0]]], ["Herzfrequenz", metrics[spec.lt2[1]]]].filter(([, item]) => item?.value != null && item.source);
  if (!named.length) return null;
  if (new Set(named.map(([, item]) => item.source)).size === 1) return `Von ${named[0][1].source}`;
  return named.map(([name, item]) => `${name} von ${item.source}`).join(" · ");
}

function thresholdMainText(metric, value) {
  return metric === "pace" && value != null ? `${zoneValueText("pace", value)} /km` : zoneValueText(metric, value);
}

// Pure: the line under the threshold row when no recorded effort of the window supports the value
// (#3920, C5); never a claim that the value is wrong. Null without a best effort or when it holds.
function thresholdEffortNote(sport, thresholds = state.data?.performance?.thresholds) {
  const found = thresholds?.unsupported_by_recent_effort?.[sport];
  if (!found) return null;
  const best = sport === "ride" ? `20-min-Bestwert ${Math.round(found.best_w)} W` : `5-km-Bestwert ${thresholdMainText("pace", found.best_pace_seconds_per_km)}`;
  return `${best} (${found.window_days} T.) · Test empfohlen`;
}

// Pure: the line under Z5 of the heart-rate zones when a chest-strap recording exceeds the stored max HR (#3920, C6).
function recordedMaxHrNote(thresholds = state.data?.performance?.thresholds) {
  const found = thresholds?.recorded_max_hr_above;
  return found ? `Brustgurt ${Math.round(found.value)} bpm am ${dateLabel(found.date)}` : null;
}

function zoneEditName(label, attributes) {
  if (attributes.zoneEdit === "lt1") return "Schwellen bearbeiten";
  const kind = attributes.zoneEnvironment ? `${ZONE_KIND_TITLES[attributes.zoneEdit]} · Indoor` : ZONE_KIND_TITLES[attributes.zoneEdit];
  return `Zonen ${label.toLowerCase()}: ${kind}`;
}

function zoneEditButton(label, attributes) {
  const button = messageActionButton("edit", zoneEditName(label, attributes));
  Object.assign(button.dataset, attributes);
  return button;
}

// A small yellow "i" names the origin of a threshold row in a popover (athlete decision 2026-11-12, #2427).
let thresholdInfoId = 0;
function thresholdOriginInfo(label, text) {
  const button = h("button", { type: "button", className: "threshold-info", "aria-label": `Herkunft ${label}` }, "i");
  const info = h("div", { className: "analysis-info-tooltip", id: `threshold-info-${++thresholdInfoId}` }, text);
  bindAnalysisPopover(button, info);
  return [button, info];
}

function thresholdBox(sport) {
  const rows = thresholdRows(sport);
  const heading = h("h3", null, "Schwellen", rows.validFrom ? h("small", null, `gilt seit ${dateLabel(String(rows.validFrom).slice(0, 10))}`) : null);
  const grid = h("div", "zone-thresholds", h("span"), h("span", "zone-muted", rows.metric === "power" ? "Leistung" : "Pace"), h("span", "zone-muted", "Herzfrequenz"));
  const lt2Label = sport === "ride" ? "Anaerob (LT2) / FTP" : "Anaerob (LT2)";
  const lines = [{ label: "Aerob (LT1)", values: rows.lt1, origin: rows.origins.lt1, main: "lt1-main", hr: "lt1-hr" }, { label: lt2Label, values: rows.lt2, origin: rows.origins.lt2, main: "lt2-main", hr: "lt2-hr" }];
  for (const { label, values, origin, ...names } of lines) {
    grid.append(h("span", "zone-muted", label, origin ? thresholdOriginInfo(label, origin) : null),
      h("b", { dataset: { threshold: names.main } }, thresholdMainText(rows.metric, values.main)),
      h("b", { dataset: { threshold: names.hr } }, values.hr == null ? "—" : `${Math.round(values.hr)} bpm`));
  }
  const effort = thresholdEffortNote(sport);
  if (effort) grid.append(h("p", { className: "zone-note", dataset: { thresholdNote: "effort" } }, effort));
  const foot = h("p", "zone-source", zoneEditButton("Bearbeiten", { zoneEdit: "lt1" }));
  return h("section", { className: "zone-box", dataset: { zoneBox: "thresholds" } }, heading, grid, thresholdEstimateArea(sport), foot);
}

// "Aus Einheiten schätzen" (#4518): the LT1 and LT2 of the sport from the sessions of one window, each
// method with its own "Übernehmen" (each LT2 value on its own, F8); nothing changes without the athlete's tap.
const THRESHOLD_WINDOWS = [6, 8, 12];
let thresholdWindowWeeks = 8;
let thresholdEstimates = null;
let thresholdEstimateRead = 0;

// The newest read wins; the rows follow it.
async function loadThresholdEstimates() {
  const read = ++thresholdEstimateRead;
  try {
    const result = await api(`/api/thresholds/estimates?weeks=${thresholdWindowWeeks}`);
    if (read === thresholdEstimateRead) thresholdEstimates = result;
  } catch (error) {
    if (read === thresholdEstimateRead) {
      thresholdEstimates = null;
      toast(error.message, true);
    }
  }
  if (read === thresholdEstimateRead) refreshThresholdBox();
}

function setThresholdWindow(weeks) {
  if (!THRESHOLD_WINDOWS.includes(weeks) || weeks === thresholdWindowWeeks) return;
  thresholdWindowWeeks = weeks;
  refreshThresholdBox();
  document.querySelector('#zoneOverview [data-threshold-weeks][aria-pressed="true"]')?.focus();
  void loadThresholdEstimates();
}

const THRESHOLD_ROW_NAMES = {
  lt1: { dfa_alpha1: "DFA-α1 0,75", step_test: "Stufentest" },
  lt2: { dfa_alpha1: "DFA-α1 0,5", step_test: "Stufentest", critical_speed: "Kritische Geschwindigkeit (CS)", critical_power: "Kritische Leistung (CP)" },
};
// Any other method is a provider's own value, named after it (as the offers do).
const THRESHOLD_LOCAL_METHODS = new Set(["dfa_alpha1", "step_test", "steady_sessions", "critical_speed", "critical_power"]);
const thresholdProviderName = (method) => String(method).charAt(0).toUpperCase() + String(method).slice(1);
const THRESHOLD_STEADY_NAMES = { run: "Lockere Läufe am LT1-Puls", ride: "Lockere Fahrten am LT1-Puls" };
// What a row's sessions are called: [one, many].
const THRESHOLD_SESSION_NOUNS = { dfa_alpha1: { lt1: ["Lauf", "Läufe"], lt2: ["harter Lauf", "harte Läufe"] }, step_test: ["Test", "Tests"], steady_sessions: { run: ["Lauf", "Läufe"], ride: ["Fahrt", "Fahrten"] } };

// Pure: "10.10.–03.12." for a span of days, "21.11." for one day, "" without one.
function thresholdSpan(from, to) {
  const day = (iso) => {
    const [, month, date] = /^\d{4}-(\d{2})-(\d{2})/.exec(String(iso || "")) || [];
    return date ? `${date}.${month}.` : "";
  };
  const [start, end] = [day(from), day(to)];
  return start && end && start !== end ? `${start}–${end}` : end || start;
}

// Pure: the sessions and days a row rests on, or why it has no value.
function thresholdRowBasis(sport, threshold, row) {
  if (row.status !== "ok") return String(row.reason || "");
  const span = thresholdSpan(row.from, row.to);
  // A provider's day is not bound to the window: it keeps its year.
  if (!THRESHOLD_LOCAL_METHODS.has(row.method)) return row.to ? `vom ${dateLabel(String(row.to).slice(0, 10))}` : "";
  // CS/CP usually lie a few percent above the sustainable threshold (athlete decision B2, #3919).
  if (row.durations_s) return [`Bestwerte ${lt2Duration(row.durations_s)}`, span, "meist einige Prozent über der Dauerschwelle"].filter(Boolean).join(" · ");
  const nouns = THRESHOLD_SESSION_NOUNS[row.method];
  const [one, many] = (nouns?.[threshold] || nouns?.[sport] || nouns || []);
  return [row.sessions == null || !one ? "" : AppFormat.plural(row.sessions, one, many), span].filter(Boolean).join(" · ");
}

// Pure: the values of a row, heart rate first; the DFA-α1 heart rate carries its cited limits (#3920, C7).
function thresholdRowValues(row) {
  if (row.status !== "ok") return "unbekannt";
  const { heart_rate_bpm: heartRate, pace_seconds_per_km: pace, power_w: power } = row.values;
  return [heartRate == null ? null : `${heartRate} bpm${lt2RangeText({ value: "heart_rate" }, row)}`, pace == null ? null : thresholdMainText("pace", pace), power == null ? null : `${power} W`].filter(Boolean).join(" · ");
}

// Pure: one row of the estimates as the list shows it; `adopt` keeps the server's request bodies, the LT2
// ones as the values to choose from.
function thresholdEstimateRow(sport, threshold, row) {
  const bodies = row.adopt || [];
  return {
    sport,
    threshold,
    source: row.method,
    name: row.method === "steady_sessions" ? THRESHOLD_STEADY_NAMES[sport] : THRESHOLD_ROW_NAMES[threshold][row.method] || thresholdProviderName(row.method),
    // The receipt names the method, not its α1 cut-off (approved receipt, #4518).
    receiptName: row.method === "dfa_alpha1" ? "DFA-α1" : null,
    quality: row.quality,
    inEffect: row.in_effect === true,
    unknown: row.status !== "ok",
    values: thresholdRowValues(row),
    basis: thresholdRowBasis(sport, threshold, row),
    window_weeks: bodies[0]?.window_weeks ?? null,
    activity_id: bodies[0]?.activity_id ?? null,
    adopt: threshold === "lt2" ? bodies.map((body) => ({ value: body.value, shown: body.shown, label: LT2_VALUE_LABELS[body.value](body.shown) })) : bodies,
  };
}

function thresholdEstimateArea(sport) {
  if (!thresholdEstimates?.sports?.[sport]) return null;
  const switcher = h("fieldset", "segmented-control", h("legend", "sr-only", "Zeitraum"), ...THRESHOLD_WINDOWS.map((weeks) => {
    const button = h("button", { type: "button", "aria-pressed": String(weeks === thresholdWindowWeeks), dataset: { thresholdWeeks: String(weeks) } }, `${weeks} Wochen`);
    button.addEventListener("click", () => setThresholdWindow(weeks));
    return button;
  }));
  // The rows of another window wait for their own read.
  const groups = thresholdEstimates.weeks !== thresholdWindowWeeks ? [] : [["lt1", "Aerob (LT1)"], ["lt2", "Anaerob (LT2)"]].flatMap(([threshold, title]) => {
    const rows = thresholdEstimates.sports[sport][threshold] || [];
    return rows.length ? [h("h5", null, title), h("ul", { dataset: { thresholdList: threshold } }, ...rows.map((row) => thresholdEstimateItem(thresholdEstimateRow(sport, threshold, row))))] : [];
  });
  return h("div", { className: "lt2-sources", dataset: { thresholdEstimates: sport } }, h("h4", null, "Aus Einheiten schätzen"), switcher, ...groups);
}

function lt2Duration(seconds) {
  const minutes = seconds.map((value) => Math.round(value / 60));
  return minutes.length > 1 ? `${minutes.slice(0, -1).join(", ")} und ${minutes.at(-1)} min` : `${minutes[0]} min`;
}

const LT2_VALUE_LABELS = { heart_rate: (number) => `Herzfrequenz ${number} bpm`, pace: (number) => `Pace ${thresholdMainText("pace", number)}`, power: (number) => `Leistung ${number} W` };

// Pure: the adoptable values of one local estimate, each with its label (F8).
function lt2AdoptValues(source, estimate) {
  if (estimate?.status !== "ok") return [];
  return [["heart_rate", estimate.heart_rate_bpm], ["pace", estimate.pace_seconds_per_km], ["power", estimate.power_w]]
    .filter(([, shown]) => shown != null)
    .map(([value, shown]) => ({ value, shown, label: LT2_VALUE_LABELS[value](shown) }));
}

// The cited limits of agreement after the value they belong to (#3920, C7): "(−24/+16)" for the DFA-α1 heart rate.
function lt2RangeText(item, estimate) {
  const range = item.value === "heart_rate" ? estimate.range?.heart_rate_bpm : null;
  const signed = (number) => (number < 0 ? `−${-number}` : `+${number}`);
  return range ? ` (${signed(range[0])}/${signed(range[1])})` : "";
}

// The quality of a local estimate; the method name says what it is (#3297: no qualifier word).
const LT2_QUALITY_CHIPS = { good: ["Qualität gut", "status-chip success"], low: ["Qualität mittel", "status-chip warning"] };

// "Übernehmen" of a row that is not the value in effect: the LT1 estimate and the step test's LT1 go
// to the first threshold, every LT2 value through its adoption with the window (#4518).
function adoptThresholdRow(row, button) {
  if (row.threshold === "lt2") return adoptLt2(row.sport, row, button);
  const [body] = row.adopt;
  if (row.source === "step_test") return adoptStepTestValue(body.step_test, { key: "lt1", adopt: { heart_rate_bpm: body.heart_rate_bpm } }, button).then(loadZones);
  return adoptFirstThresholdPercent(Number(body.percent_lthr), button, body.window_weeks);
}

function thresholdEstimateItem(row) {
  const chips = [];
  if (LT2_QUALITY_CHIPS[row.quality]) {
    const [text, className] = LT2_QUALITY_CHIPS[row.quality];
    chips.push(h("span", className, text));
  }
  if (row.inEffect) chips.push(h("span", "status-chip success", "gilt"));
  const values = h("span", { className: "lt2-source-values", dataset: row.unknown ? { unknown: "" } : {} }, row.values);
  const item = h("li", { className: "lt2-source", dataset: { lt2Source: row.source } }, h("span", "lt2-source-name", row.name, ...chips), values, h("span", "lt2-source-basis", row.basis));
  if (row.adopt.length && !row.inEffect) {
    const button = h("button", { type: "button", className: "push-button" }, "Übernehmen");
    button.addEventListener("click", () => { void adoptThresholdRow(row, button); });
    item.append(button);
  }
  return item;
}

// The DFA row offers its values one by one (F8); a single value is adopted at once.
function chooseLt2Values(row) {
  const dialog = $("#lt2AdoptDialog");
  if (!dialog) return Promise.resolve([]);
  $("#lt2AdoptTitle").textContent = `${row.name} übernehmen`;
  const ride = (row.sport || zoneSport) === "ride";
  $("#lt2AdoptMessage").textContent = `Als ${ride ? "Anaerob (LT2) / FTP" : "Anaerob (LT2)"} ${ride ? "Radfahren" : "Laufen"}, gilt ab heute.`;
  const boxes = row.adopt.map((item) => h("input", { type: "checkbox", checked: true, value: item.value }));
  $("#lt2AdoptValues").replaceChildren(...row.adopt.map((item, index) => h("label", "chip", boxes[index], h("span", null, item.label))));
  return new Promise((resolve) => {
    const finish = (chosen) => { dialog.onclose = null; resolve(chosen); };
    $("#lt2AdoptCancel").onclick = () => dialog.close();
    dialog.onclose = () => finish(dialog.returnValue === "adopt" ? row.adopt.filter((_, index) => boxes[index].checked) : []);
    $("#lt2AdoptAccept").onclick = () => { dialog.returnValue = "adopt"; };
    dialog.returnValue = "";
    dialog.showModal();
  });
}

async function adoptLt2(sport, row, button) {
  const chosen = row.adopt.length > 1 ? await chooseLt2Values(row) : row.adopt;
  if (!chosen.length) return;
  setSaving(button, true);
  // Pulse and pace of one row share one receipt and one undo (#4518).
  const shown = { texts: [], changes: [], hints: [], previews: [] };
  try {
    for (const item of chosen) {
      if (!await adoptLt2Value(sport, row, item, {}, shown)) break;
    }
  } finally { setSaving(button, false); }
}

// Pure: the receipts of one row so far with `receipt` added, as one receipt.
function mergedLt2Receipt(shown, receipt) {
  if (receipt.text) shown.texts.push(receipt.text);
  shown.changes.push(...(receipt.changes || []));
  shown.hints.push(...(receipt.hints || []));
  shown.previews.push(...(receipt.previews || []));
  return { text: shown.texts.join(" · "), changes: shown.changes, hints: shown.hints, previews: shown.previews };
}

// One value; the server asks for the second step above 5 % (F9) or before replacing an entered value.
async function adoptLt2Value(sport, row, item, flags, shown = null) {
  try {
    const result = await api("/api/zones/lt2/adopt", { method: "POST", body: JSON.stringify({ sport, source: row.source, value: item.value, shown: item.shown, ...(row.activity_id ? { activity_id: row.activity_id } : {}), ...(row.window_weeks ? { window_weeks: row.window_weeks } : {}), ...flags }) });
    const receipt = result.threshold_receipt;
    const merged = mergedLt2Receipt(shown || { texts: [], changes: [], hints: [], previews: [] }, receipt);
    const name = row.receiptName || row.name;
    if (merged.text) showZoneReceipt(`${name}: ${merged.text}`, merged.changes, merged);
    // From the calendar's step test (#3833) the zone receipt is out of view; undo stays in the zones.
    if (row.activity_id || !receipt.text) toast(`${name}: ${item.label} ${receipt.text ? "übernommen" : "bereits übernommen"}`);
    await reloadZonesAndThresholds();
    return true;
  } catch (error) {
    const flag = await confirmLt2Step(error, flags);
    if (flag) return adoptLt2Value(sport, row, item, { ...flags, [flag]: true }, shown);
    if (flag === null) toast(error.message, true);
    // The value changed or is gone since it was shown: the current state shows instead (#4135).
    if (error.reason === "lt2_changed" || error.reason === "lt2_unknown") await reloadZonesAndThresholds();
    return false;
  }
}

// The confirmation a refused adoption asks for: the flag to resend, false when declined, null otherwise.
async function confirmLt2Step(error, flags) {
  if (error.reason === "lt2_deviation" && !flags.confirm_deviation) {
    const confirmed = await requestConfirmation(`${error.message} Zonen in % der Schwelle verschieben sich mit.`, { title: "Große Abweichung", confirmLabel: "Trotzdem übernehmen" });
    return confirmed && "confirm_deviation";
  }
  if (error.reason === "lt2_replace_local" && !flags.replace_local) {
    const confirmed = await requestConfirmation(error.message, { title: "Eigenen Wert ersetzen?", confirmLabel: "Ersetzen" });
    return confirmed && "replace_local";
  }
  return null;
}

// New LT1 and LT2 values as offers (#4135): one card each above the thresholds, on wide screens one
// card of rows, and a "Neue Schwelle" card in Analyse. They replace the status-strip LT2 notice.
// The local sources; any other source is the provider the value comes from, named as such.
const THRESHOLD_OFFER_SOURCES = { dfa_alpha1: "DFA-α1", critical_speed: "CS", critical_power: "CP" };
const THRESHOLD_OFFER_DFA = { lt1: ["LT1", "DFA-α1 0,75", "Läufe"], lt2: ["LT2", "DFA-α1 0,5", "harte Läufe"] };
const THRESHOLD_OFFER_UNITS = { heart_rate: "bpm", power: "W" };
const THRESHOLD_OFFER_WIDE = globalThis.matchMedia?.("(min-width: 1100px)");

// Offers just dismissed stay hidden while a read taken before the dismissal answers later
// (#4315), until the profile read queued after the dismissal has landed; every reader of the
// offers goes through thresholdOffersFor.
const dismissedThresholdOffers = new Set();

function thresholdOffersFor(sport, offers = state.data?.threshold_offers) {
  return (Array.isArray(offers) ? offers : []).filter((offer) => offer.sport === sport && !dismissedThresholdOffers.has(offer.key));
}

// A pace as m:ss, a heart rate or power as a whole number.
function thresholdOfferNumber(offer, value) {
  return offer.metric === "pace" ? AppFormat.clock(value) : String(Math.round(value));
}

// DFA-α1: the runs of its window; CS and CP: their best efforts; a provider names none.
function thresholdOfferBasis(offer, runs) {
  if (offer.source === "dfa_alpha1") return offer.sessions == null ? null : `${offer.sessions} ${runs} in ${offer.window_days} Tagen`;
  if (!(offer.source in THRESHOLD_OFFER_SOURCES) || offer.window_days == null) return null;
  return `Bestwerte in ${offer.window_days} Tagen`;
}

// Pure: the texts of one offer as the cards, the rows and the Analyse card show them.
function thresholdOfferView(offer) {
  const dfa = offer.source === "dfa_alpha1";
  const [label, dfaSource, runs] = THRESHOLD_OFFER_DFA[offer.threshold] || THRESHOLD_OFFER_DFA.lt2;
  const provider = String(offer.source || "");
  const source = dfa ? dfaSource : THRESHOLD_OFFER_SOURCES[provider] || provider.charAt(0).toUpperCase() + provider.slice(1);
  const value = offer.metric === "pace" ? AppFormat.pace(offer.value) : `${thresholdOfferNumber(offer, offer.value)} ${THRESHOLD_OFFER_UNITS[offer.metric]}`;
  const before = offer.current == null ? null : `bisher ${thresholdOfferNumber(offer, offer.current)}`;
  const basis = thresholdOfferBasis(offer, runs);
  const good = offer.quality === "good";
  const spread = offer.spread_pct == null ? null : `Spanne ${AppFormat.percent(offer.spread_pct)}`;
  const quality = good ? ["gut", spread].filter(Boolean).join(" · ") : null;
  const facts = [["Quelle", dfa ? `${source} · Brustgurt` : source], ["Basis", basis], ["Qualität", quality]].filter(([, text]) => text);
  const sessions = dfa && offer.sessions != null ? `${offer.sessions} Läufe` : null;
  return {
    label,
    source,
    title: `Neue ${label}`,
    when: thresholdOfferWhen(offer),
    value,
    before,
    facts,
    detail: [before, source, basis, good ? "gut" : null].filter(Boolean).join(" · "),
    brief: [before, dfa ? "DFA-α1" : source, sessions].filter(Boolean).join(" · "),
  };
}

// "nach dem Lauf am 21.11.": the newest session; a provider value names its own day.
function thresholdOfferWhen(offer) {
  const [, month, day] = /^\d{4}-(\d{2})-(\d{2})/.exec(String(offer?.newest || "")) || [];
  if (!day) return "";
  if (!(offer.source in THRESHOLD_OFFER_SOURCES)) return `vom ${day}.${month}.`;
  return `${offer.sport === "ride" ? "nach der Fahrt am" : "nach dem Lauf am"} ${day}.${month}.`;
}

function thresholdOfferButtons(offers, { dismiss = true } = {}) {
  const adopt = h("button", { type: "button", className: "push-button" }, "Übernehmen");
  adopt.addEventListener("click", () => { void adoptThresholdOffer(offers[0], adopt); });
  if (!dismiss) return [adopt];
  const discard = h("button", { type: "button", className: "secondary-button" }, "Verwerfen");
  discard.addEventListener("click", () => { void dismissThresholdOffers(offers, discard); });
  return [adopt, discard];
}

function thresholdOfferCard(offer) {
  const view = thresholdOfferView(offer);
  return h("section", { className: "zone-box threshold-offer", "aria-label": `Neue Schwelle ${view.label}`, dataset: { thresholdOffer: offer.key } },
    h("div", "threshold-offer-head", h("h3", null, view.title), view.when ? h("span", "zone-muted", view.when) : null),
    h("p", "threshold-offer-value", h("b", null, view.value), view.before ? h("span", "zone-muted", view.before) : null),
    h("dl", "threshold-offer-facts", ...view.facts.flatMap(([term, text]) => [h("dt", null, term), h("dd", null, text)])),
    h("div", "threshold-offer-actions", ...thresholdOfferButtons([offer])));
}

// Wide screens: every offer of the sport is a row of one card.
function thresholdOfferRows(offers) {
  const newest = offers.reduce((last, offer) => (String(offer.newest || "") > String(last.newest || "") ? offer : last));
  const when = thresholdOfferWhen(newest);
  const heading = [offers.length > 1 ? "Neue Schwellen" : "Neue Schwelle", when].filter(Boolean).join(" ");
  return h("section", { className: "zone-box threshold-offer is-rows", "aria-label": "Neue Schwellen" }, h("h3", null, heading),
    ...offers.map((offer) => {
      const view = thresholdOfferView(offer);
      return h("div", { className: "threshold-offer-row", dataset: { thresholdOffer: offer.key } }, h("b", null, view.label), h("b", "threshold-offer-row-value", view.value), h("span", "zone-muted", view.detail), ...thresholdOfferButtons([offer]));
    }));
}

function thresholdOfferBox(sport) {
  const offers = thresholdOffersFor(sport);
  const box = h("div", { className: "threshold-offers", dataset: { thresholdOffers: sport } });
  box.hidden = !offers.length;
  if (offers.length) box.append(...(THRESHOLD_OFFER_WIDE?.matches ? [thresholdOfferRows(offers)] : offers.map(thresholdOfferCard)));
  return box;
}

function refreshThresholdOffers() {
  document.querySelector("#zoneOverview [data-threshold-offers]")?.replaceWith(thresholdOfferBox(zoneSport));
  globalThis.renderAnalysisThresholdOffers?.();
}

// Übernehmen posts the offer's adopt body through the existing flow: its confirmations, receipt and undo.
async function adoptThresholdOffer(offer, button) {
  if (offer.threshold === "lt1") return adoptFirstThresholdPercent(Number(offer.adopt?.percent_lthr), button);
  if (button.disabled) return;
  const view = thresholdOfferView(offer);
  const { sport, source, value, shown } = offer.adopt;
  setSaving(button, true);
  try {
    const adopted = await adoptLt2Value(sport, { source, name: view.source }, { value, shown, label: `${view.label} ${view.value}` }, {});
    // In Analyse the zone receipt is out of view; its undo stays in Zonen & Schwellen.
    if (adopted && !button.closest("#zoneOverview")) toast(`${view.label} ${view.value} übernommen`);
  } finally { setSaving(button, false); }
}

// Verwerfen stores the dismissal; the cards follow the returned offers.
async function dismissThresholdOffers(offers, button) {
  setSaving(button, true);
  try {
    for (const offer of offers) {
      const result = await api("/api/zones/threshold-offers/dismiss", { method: "POST", body: JSON.stringify({ key: offer.key }) });
      dismissedThresholdOffers.add(offer.key);
      if (state.data) state.data.threshold_offers = result.threshold_offers;
    }
  } catch (error) {
    // The offer is gone already (offer_unknown): the current offers load instead.
    if (error.reason === "offer_unknown") await globalThis.load?.(undefined, ["profile"]);
    else toast(error.message, true);
  } finally { setSaving(button, false); }
  refreshThresholdOffers();
  // Loads run one after another: this read lands after any older one, so the stored state (and
  // the device snapshot) end without the dismissed offer, and the hiding ends.
  if (dismissedThresholdOffers.size) void globalThis.load?.(undefined, ["profile"])?.finally(() => { dismissedThresholdOffers.clear(); refreshThresholdOffers(); });
}

function zoneKindBox(sport, metric, environment = null) {
  const item = zoneConfigurationFor(sport, metric, environment) || (environment ? null : defaultZoneItem(sport, metric));
  const basis = { power: sport === "run" ? "% der Schwellenleistung" : "% der FTP", heart_rate: "bpm", pace: "% der Schwellenpace" }[metric];
  const heading = h("h3", null, environment ? `${ZONE_KIND_TITLES[metric]} · Indoor` : ZONE_KIND_TITLES[metric], h("small", null, basis));
  const box = h("section", { className: "zone-box", dataset: { zoneBox: environment ? `${metric}-${environment}` : metric } }, heading);
  const attributes = { zoneEdit: metric, zoneEnvironment: environment || "" };
  if (!item) {
    box.append(h("p", "zone-source", "Noch keine Werte – ", zoneEditButton("Anlegen", attributes)));
    return box;
  }
  const rows = zoneRows(item, metric === "pace" ? zoneMetricValue(ZONE_SPORTS[sport].lt2[0]) : null);
  const recorded = metric === "heart_rate" && !environment ? recordedMaxHrNote() : null;
  // DOM append writes a null as the text "null" (#4230): the note goes in only when there is one.
  box.append(...[h("ul", "zone-list", ...rows.map((row) => h("li", { dataset: { zone: row.zone } }, h("i"), h("span", null, row.name), h("em", null, row.range)))),
    recorded ? h("p", { className: "zone-note", dataset: { zoneNote: "max-hr" } }, recorded) : null,
    h("p", "zone-source", zoneSourceText(item), zoneEditButton(item.source === "default" ? "Anpassen" : "Bearbeiten", attributes))].filter(Boolean));
  return box;
}

function renderZoneOverview() {
  const root = $("#zoneOverview");
  if (!root) return;
  document.querySelectorAll("#zoneSportTabs [data-zone-sport]").forEach((button) => {
    const active = button.dataset.zoneSport === zoneSport;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  const boxes = [thresholdOfferBox(zoneSport), thresholdBox(zoneSport), thresholdPreviewBox(zoneSport)];
  for (const metric of ZONE_SPORTS[zoneSport].kinds) {
    boxes.push(zoneKindBox(zoneSport, metric));
    // Indoor zones of their own stay visible beside the general ones.
    if (zoneConfigurationFor(zoneSport, metric, "indoor")) boxes.push(zoneKindBox(zoneSport, metric, "indoor"));
  }
  // The editors move under a box when opened; they go back before the boxes are replaced.
  const editors = [$("#firstThresholdEditor"), $("#zoneEditor")];
  editors.forEach((editor) => { editor.hidden = true; });
  $("#zoneReceipt").after(...editors);
  root.replaceChildren(...boxes);
}

function refreshThresholdBox() {
  const box = document.querySelector('#zoneOverview [data-zone-box="thresholds"]');
  if (box) box.replaceWith(thresholdBox(zoneSport));
}

function showZoneSport(sport) {
  if (!ZONE_SPORTS[sport]) return;
  zoneSport = sport;
  renderZoneOverview();
}

// "Bearbeiten" opens the existing form under its box, prefilled with the values in effect.
function openZoneEditor(button) {
  const box = button.closest("[data-zone-box]");
  if (button.dataset.zoneEdit === "lt1") {
    openThresholdEditor(box);
    return;
  }
  $("#zoneSport").value = zoneSport;
  $("#zoneMetric").value = button.dataset.zoneEdit;
  $("#zoneEnvironment").value = button.dataset.zoneEnvironment || "";
  renderZoneEditor();
  const editor = $("#zoneEditor");
  $("#firstThresholdEditor").hidden = true;
  editor.hidden = false;
  box.after(editor);
  $("#zoneLimits").focus();
}

function selectedZoneConfigurations() {
  const shown = zoneConfigurationFor($("#zoneSport").value, $("#zoneMetric").value, $("#zoneEnvironment").value || null);
  return shown ? zoneConfigurations.filter((item) => item.key === shown.key) : [];
}

// Pure: the editor values in effect today, or the current threshold from the performance
// values when the kind has no zones yet (#2262).
function zoneEditorValues(sport, metric, shown, metricValue = zoneMetricValue, defaults = zoneDefaults) {
  if (shown) return { threshold: shown.threshold ?? "", maximum: shown.maximum ?? "", limits: zoneLimitsText(shown) };
  const spec = ZONE_SPORTS[sport] || {};
  const threshold = { power: metricValue(spec.power), heart_rate: metricValue(spec.lt2?.[1]) }[metric] ?? "";
  // The standard zones prefill the limits; heart rate is in bpm of the threshold pulse and ends at the maximum.
  const standard = defaultZoneItem(sport, metric, defaults, metricValue);
  const maximum = metric === "heart_rate" ? metricValue(spec.maximum) ?? "" : "";
  let limits = standard ? zoneLimitsOf(standard) : [];
  if (standard && metric === "heart_rate") limits = [...limits.slice(0, -1).map((limit) => Math.round(standard.threshold * limit / 100)), maximum || Math.round(standard.threshold * 1.1)];
  return { threshold, maximum, limits: limits.join(", ") };
}

function renderZoneEditor() {
  const sport = $("#zoneSport").value;
  const metric = $("#zoneMetric").value;
  const labels = ZONE_METRIC_LABELS[metric];
  const selected = selectedZoneConfigurations();
  const local = selected.find((item) => item.source === "local");
  const values = zoneEditorValues(sport, metric, local || selected[0]);
  $("#zoneThresholdLabel").textContent = labels.threshold;
  $("#zoneThresholdField").hidden = !labels.threshold;
  $("#zoneThreshold").required = Boolean(labels.threshold);
  $("#zoneMaximumField").hidden = metric !== "heart_rate";
  $("#zoneLimitsLabel").textContent = labels.limits;
  $("#zoneThreshold").value = values.threshold;
  $("#zoneMaximum").value = values.maximum;
  $("#zoneLimits").value = values.limits;
  $("#zoneRemoveButton").hidden = !local;
  $("#zoneFromBeginningField").hidden = selected.length > 0;
  $("#zoneFromBeginning").checked = false;
  $("#zoneValidFrom").disabled = false;
  $("#zoneValidFrom").max = zoneToday;
  $("#zoneValidFrom").value = zoneToday;
  $("#zoneRemoveButton").dataset.key = local?.key || "";
  const sources = $("#zoneSources");
  sources.replaceChildren(...selected.map((item) => {
    const threshold = item.threshold == null ? "" : ` · Schwelle ${item.threshold}`;
    return h("li", null, `${item.source === "local" ? "Lokal (gilt)" : item.label || item.source}${threshold} · ${zoneLimitsText(item)}`);
  }));
}

function toggleZoneFromBeginning() {
  const beginning = $("#zoneFromBeginning").checked;
  $("#zoneValidFrom").disabled = beginning;
  $("#zoneValidFrom").required = !beginning;
}

function zoneNumber(value) {
  return value === "" ? null : Number(value);
}

async function saveZones(event) {
  event.preventDefault();
  const metric = $("#zoneMetric").value;
  const button = $("#zoneSaveButton");
  const limits = $("#zoneLimits").value.split(/[\s,;]+/).filter(Boolean).map(Number);
  setSaving(button, true);
  try {
    const result = await api("/api/zones", {
      method: "PUT",
      body: JSON.stringify({
        sport: $("#zoneSport").value,
        metric,
        environment: $("#zoneEnvironment").value || null,
        ...($("#zoneFromBeginning").checked ? { from_beginning: true } : { valid_from: $("#zoneValidFrom").value }),
        threshold: ZONE_METRIC_LABELS[metric].threshold ? zoneNumber($("#zoneThreshold").value) : null,
        maximum: metric === "heart_rate" ? zoneNumber($("#zoneMaximum").value) : null,
        [ZONE_METRIC_LABELS[metric].key]: limits,
      }),
    });
    showZoneReceipt("Lokale Zonen gespeichert", [result.change]);
    await reloadZonesAndThresholds();
  } catch (error) { toast(error.message, true); }
  finally { setSaving(button, false); }
}

async function removeZones() {
  const button = $("#zoneRemoveButton");
  const confirmed = await requestConfirmation("Danach gelten wieder die Zonen des Anbieters.", { title: "Lokale Zonen entfernen?", danger: true, confirmLabel: "Entfernen" });
  if (!confirmed) return;
  setSaving(button, true);
  try {
    const result = await api("/api/zones/remove", { method: "PUT", body: JSON.stringify({ key: button.dataset.key, confirmed: true }) });
    showZoneReceipt("Lokale Zonen entfernt", [result.change]);
    await reloadZonesAndThresholds();
  } catch (error) { toast(error.message, true); }
  finally { setSaving(button, false); }
}

// A zone change moves LT1 and LT2, which the performance values and the offers carry; the zones draw after them.
async function reloadZonesAndThresholds() {
  await globalThis.load?.(undefined, ["performance", "profile"]);
  await loadZones();
}

// One receipt with one undo of its whole batch: a threshold change's zones taken over later join it,
// so Rückgängig undoes them all (#4524). `hints` and `previews` are a threshold receipt's.
function showZoneReceipt(message, changes, { hints = [], previews = [] } = {}) {
  const receipt = $("#zoneReceipt");
  let batch = (changes || []).filter((change) => change?.id);
  const main = h("p", null, h("span", null, `${message}. `));
  if (batch.length) {
    const undo = h("button", { type: "button", className: "message-undo" }, "Rückgängig");
    undo.addEventListener("click", async () => {
      setSaving(undo, true);
      try {
        await api("/api/change-history/undo-batch", { method: "POST", body: JSON.stringify({ changes: batch }) });
        receipt.replaceChildren(h("p", null, "Zurückgenommen."));
        // The receipt no longer shows its previews; the zone page may list them again.
        receiptPreviewHashes = new Set();
        await reloadZonesAndThresholds();
      } catch (error) {
        setSaving(undo, false);
        toast(error.message, true);
      }
    });
    main.append(undo);
  }
  receiptPreviewHashes = new Set(previews.map((preview) => preview.expected_after_hash));
  const previewLine = (preview) => zonePreviewLine(preview, () => batch, (result, line) => {
    batch = result.changes;
    line.replaceChildren(`${result.text}.`);
  });
  receipt.replaceChildren(main, ...hints.map((hint) => h("p", { dataset: { zoneHint: "lt1" } }, hint)), ...previews.map(previewLine));
  receipt.hidden = false;
}

// One preview with "Übernehmen" (`POST /api/thresholds/zones`); `batch` gives the undo batch it
// joins, `adopted(result, line)` follows a taken-over preview.
function zonePreviewLine(preview, batch, adopted) {
  const adopt = h("button", { type: "button", className: "push-button" }, "Übernehmen");
  const line = h("p", { dataset: { zonePreview: preview.environment || "general" } }, h("span", null, `${preview.text} `), adopt);
  adopt.addEventListener("click", async () => {
    setSaving(adopt, true);
    try {
      const result = await api("/api/thresholds/zones", { method: "POST", body: JSON.stringify({ sport: preview.sport, environment: preview.environment, expected_after_hash: preview.expected_after_hash, changes: batch() }) });
      adopted(result, line);
      await reloadZonesAndThresholds();
    } catch (error) {
      setSaving(adopt, false);
      toast(error.message, true);
    }
  });
  return line;
}

// The previews of `sport` still waiting in the zone data, a change over MCP's included (#4525);
// those the receipt shown already offers stay there. Taken over, the receipt names it with its undo.
function thresholdPreviewBox(sport, previews = zoneThresholdPreviews) {
  const waiting = previews.filter((preview) => preview.sport === sport && !receiptPreviewHashes.has(preview.expected_after_hash));
  const box = h("div", { className: "fine-print settings-message", dataset: { zoneBox: "previews" } },
    ...waiting.map((preview) => zonePreviewLine(preview, () => [], (result) => showZoneReceipt(result.text, result.changes))));
  box.hidden = !waiting.length;
  return box;
}
