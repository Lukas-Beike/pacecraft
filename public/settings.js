// Profile values as the form presents them.
let profileSaveInFlight = false;
function profileFormValues(form) {
  return Object.fromEntries(new FormData(form));
}

function profileSaveConfirmed(changed, saved) {
  return Object.keys(changed).every((key) => Object.hasOwn(saved, key) && typeof saved[key] === "string");
}

function profileFieldText(value) {
  return typeof value === "string" ? value : "";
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
  const button = event.submitter || event.currentTarget.querySelector(".save-bar button[type=submit]");
  setSaving(button, true);
  const form = event.currentTarget;
  const generation = state.sessionGeneration;
  const submittedForm = JSON.stringify([...new FormData(form)]);
  try {
    const changed = determineChangedProfileFields(profileFormValues(form), state.profileBaseline);
    const saved = await api("/api/profile", { method: "PUT", body: JSON.stringify(changed) });
    if (!profileSaveConfirmed(changed, saved)) {
      throw new Error("Die Profilbestätigung ist unvollständig. Der Entwurf bleibt erhalten.");
    }
    state.profileBaseline = { ...state.profileBaseline, ...changed };
    if (generation !== state.sessionGeneration) return;
    state.profileDirty = JSON.stringify([...new FormData(form)]) !== submittedForm;
    setDirtyIndicator("profileDirtyIndicator", state.profileDirty);
    // The birth year and the sex decide the skinfold body fat and sites (#3099).
    if (Object.hasOwn(changed, "birth_year") || Object.hasOwn(changed, "sex")) resetSkinfolds();
    toast("Profil gespeichert");
    setSaving(button, false);
    await load();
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
    invalidateProviderChecks();
    void loadProviderChecks();
    // Loads that started before the deletion are dropped instead of rendered.
    state.loadSequence += 1;
    state.replaceDataOnLoad = true;
    state.loadedAreas.clear();
    await load();
  } catch (error) { toast(error.message, true); } finally { release(); }
}

