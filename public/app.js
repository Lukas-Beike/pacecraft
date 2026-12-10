restoreAnalysisPeriods();
const confirmationDialog = $("#confirmationDialog");
const confirmationForm = $("#confirmationDialogForm");
const confirmationInput = $("#confirmationDialogInput");
confirmationForm?.addEventListener("submit", (event) => {
  event.preventDefault();
  const expectedText = confirmationDialog?.dataset.expectedText || "";
  if (expectedText && confirmationInput?.value !== expectedText) {
    confirmationInput?.setCustomValidity("Bestätigungstext stimmt nicht überein.");
    confirmationInput?.reportValidity();
    confirmationInput?.focus();
    return;
  }
  confirmationInput?.setCustomValidity("");
  settleConfirmation(expectedText ? confirmationInput.value : true);
  confirmationDialog?.close();
});
$("#confirmationDialogCancel")?.addEventListener("click", () => {
  settleConfirmation(false);
  confirmationDialog?.close();
});
confirmationDialog?.addEventListener("close", () => settleConfirmation(false));

document.querySelectorAll(".nav-item").forEach((link) => link.addEventListener("click", (event) => {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const linkedRoute = String(link.getAttribute("href") || "").replace(/^#/, "").trim();
  void AppRouter.navigate(linkedRoute || link.dataset.route, { historyMode: "push" });
}));
// The skip link must not reach the hash router: it moves the focus to the content.
document.querySelector(".skip-link")?.addEventListener("click", (event) => {
  event.preventDefault();
  document.querySelector("#main")?.focus();
});

// Alt+1 and Alt+2 open the main views in navigation order (#2812): never while typing or behind a dialog or menu;
// Ctrl+Alt (AltGr) types characters, so it is left alone.
document.addEventListener("keydown", (event) => {
  const position = /^Digit([1-2])$/.exec(event.code)?.[1];
  if (!position || !event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.repeat) return;
  if (event.target?.closest?.("input, textarea, select, [contenteditable]") || document.querySelector("dialog[open], [role='menu']:popover-open")) return;
  const link = document.querySelectorAll(".desktop-nav .nav-item")[Number(position) - 1];
  if (!link) return;
  event.preventDefault();
  link.click();
});
document.querySelectorAll("[data-more-segment]").forEach((link) => link.addEventListener("click", (event) => {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  void AppRouter.navigate(`more/${link.dataset.moreSegment}`, { historyMode: "push" });
}));
document.querySelectorAll("dialog").forEach((dialog) => dialog.addEventListener("close", () => restoreDialogFocus(dialog)));

$("#loginForm").addEventListener("submit", login);
$("#loginPasswordToggle").addEventListener("click", toggleLoginPassword);
installLoginDialogGuards();
$("#appearanceSelect").addEventListener("change", (event) => {
  const appearance = applyAppearance(event.target.value);
  try { localStorage.setItem(APPEARANCE_KEY, appearance); } catch { }
});
// A setup link that names a provider opens that provider's card.
document.addEventListener("click", (event) => {
  const link = event.target.closest?.('a[href="#more/connections"][data-connection]');
  if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  void AppRouter.navigate("more/connections", { historyMode: "push" }).then((shown) => { if (shown) openConnectionCard(link.dataset.connection); });
});
$("#garminSyncButton").addEventListener("click", syncGarmin);
$("#yazioCheckButton").addEventListener("click", checkYazioConnection);
bindProviderChecks();
$("#wahooConnectButton").addEventListener("click", connectWahoo);
$("#wahooDisconnectButton").addEventListener("click", disconnectWahoo);
for (const provider of Object.keys(CREDENTIAL_FORMS)) {
  $("#" + credentialFormIds(provider).form).addEventListener("submit", (event) => saveProviderCredentials(event, provider));
  $("#" + credentialFormIds(provider).form).addEventListener("input", () => syncCredentialPasswordRow(provider));
  for (const field of CREDENTIAL_FORMS[provider]) {
    $("#" + credentialFieldIds(field).clear).addEventListener("click", () => clearProviderCredential(field, provider));
  }
}
$("#mcp-credential-form").addEventListener("submit", createMcpCredential);
$("#mcp-credential-form").addEventListener("change", syncMcpScopeFields);
$("#mcpTokenCopy").addEventListener("click", copyMcpToken);
$("#connection-mcp").addEventListener("toggle", (event) => { if (!event.currentTarget.open) hideMcpToken(); });
$("#garmin-login-form").addEventListener("submit", submitGarminLogin);
$("#garmin-mfa-form").addEventListener("submit", submitGarminMfa);
$("#garmin-mfa-cancel").addEventListener("click", cancelGarminMfa);
$("#garmin-disconnect").addEventListener("click", disconnectGarmin);
$("#garminFullResyncButton").addEventListener("click", () => fullResync(providerIds().garmin));
$("#profileForm").addEventListener("submit", saveProfile);
$("#profileForm").addEventListener("input", (event) => {
  if (event.target.form !== event.currentTarget) return;
  state.profileDirty = true; setDirtyIndicator("profileDirtyIndicator", true);
});
// A closed profile section cannot show its invalid field: open it first.
$("#profileForm").addEventListener("invalid", (event) => {
  event.target.closest?.("details")?.setAttribute("open", "");
}, true);
$("#diagnosticsButton").addEventListener("click", downloadDiagnostics);
$("#diagnosticsDeleteButton")?.addEventListener("click", deleteDiagnostics);
$("#changeHistorySection").addEventListener("toggle", (event) => { if (event.currentTarget.open) void loadChangeHistory(); });
$("#changeHistoryMore").addEventListener("click", () => void loadChangeHistory(true));
$("#logsRefreshButton").addEventListener("click", loadLogs);
$("#logsDownloadButton").addEventListener("click", downloadServerLogs);
$("#logsDeleteButton")?.addEventListener("click", deleteServerLogs);
$("#privacyExportButton").addEventListener("click", downloadPrivacyExport);
$("#privacyDeleteButton").addEventListener("click", deletePrivacyData);
$("#notificationEnableButton").addEventListener("click", enableNotifications);
$("#notificationTypes").addEventListener("change", savePushType);
$("#backupDownloadButton").addEventListener("click", () => { downloadDatabaseBackup().catch((error) => toast(error.message, true)); });
$("#backupRestoreButton").addEventListener("click", restoreDatabaseBackup);
$("#backupFileInput").addEventListener("change", restoreDatabaseBackup);
$("#logoutButton").addEventListener("click", logout);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") saveStateSnapshot();
  else scheduleMobileViewportLayout();
  handleSyncVisibility();
});
globalThis.addEventListener("resize", scheduleMobileViewportLayout, { passive: true });
globalThis.addEventListener("orientationchange", scheduleMobileViewportLayout, { passive: true });
globalThis.addEventListener("pageshow", () => {
  connectStateEvents();
  scheduleMobileViewportLayout();
}, { passive: true });
globalThis.visualViewport?.addEventListener("resize", scheduleMobileViewportLayout, { passive: true });
globalThis.visualViewport?.addEventListener("scroll", scheduleMobileViewportLayout, { passive: true });
globalThis.addEventListener("pagehide", saveStateSnapshot);
globalThis.addEventListener("pagehide", disconnectStateEvents);
globalThis.addEventListener("beforeunload", (event) => {
  if (!hasUnsavedChanges()) return;
  event.preventDefault();
});
registerServiceWorker();
setupConnectivityStatus();
setupOutbox();
renderNotificationStatus();
setupSyncStatusMonitoring();
scheduleMobileViewportLayout();
AppRouter.configure({
  hasUnsavedChanges,
  confirmDiscardChanges,
  discardUnsavedChanges,
  renderActiveRoute,
  renderStatus,
  restoreRouteScroll,
  ensureRouteData,
});
void AppRouter.syncFromHash();
void bootstrapAuth();
