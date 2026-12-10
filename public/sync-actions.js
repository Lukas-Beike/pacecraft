// One athlete action on a control: busy state, `run` (returns the success toast), reload, error toast and cleanup.
// `lock` names the state.localSync entry (its one key) that blocks a second tap; `rerender` lets the settings redraw the control.
async function runAction(control, run, { lock, busyText, idleText, pulse, rerender } = {}) {
  const flag = lock && Object.keys(lock)[0];
  if (!control || (flag && state.localSync[flag])) return;
  if (flag) state.localSync[flag] = true;
  control.disabled = true;
  if (busyText) control.textContent = busyText;
  if (pulse) control.classList.add("busy");
  try {
    toast(await run());
    await load();
  } catch (error) { toast(error.message, true); await load(); }
  finally {
    if (flag) state.localSync[flag] = false;
    if (pulse) control.classList.remove("busy");
    if (rerender) renderSettings(state.data || {});
    else {
      control.disabled = false;
      if (idleText) control.textContent = idleText;
    }
  }
}

// Starts a provider job and follows it to the end; a failed job throws its own cause.
async function runSyncJob(path, body, failure, requireId = false) {
  const result = await api(path, { method: "POST", body });
  if (requireId && !result?.id) throw new Error("Die Jobbestätigung fehlt.");
  const completed = await waitForSyncJob(result.id);
  if (completed.status === "failed") throw new Error(providerJobErrorDetail(completed) || globalThis.AppApi.messageForReason(completed.reason, failure));
  return completed;
}

const partially = (job) => (job.status === "partial" ? "teilweise " : "");

function syncGarmin() {
  return runAction($("#garminSyncButton"), async () => {
    $("#garminSyncDays")?.removeAttribute?.("data-dirty");
    const days = $("#garminSyncDays")?.value || state.data?.sync_settings?.garmin_days || 84;
    const job = await runSyncJob("/api/garmin/sync", JSON.stringify({ days }), "Garmin-Synchronisierung fehlgeschlagen.");
    // A rate limit that cut the run short is named with the next attempt, never reported as synced (#4735).
    if (job.status === "partial" && job.error_class === "rate_limited") return await garminRateLimitLine();
    return `Garmin ${partially(job)}synchronisiert`;
  }, { lock: { garmin: true }, busyText: "Garmin wird synchronisiert…", idleText: "Garmin synchronisieren" });
}

// The retry time stands in the freshness the app reads next; the line follows it.
async function garminRateLimitLine() {
  await load();
  const garmin = providerIds().garmin;
  const entry = (state.data?.provider_freshness || []).find((item) => item.provider === garmin && item.error_code === "rate_limited" && item.next_retry_at);
  return rateLimitedLine(coachProviderLabel(garmin), entry?.next_retry_at, { timeZone: state.data?.profile?.timezone });
}

function fullResyncButtonSelector(source) {
  return `#${source}FullResyncButton`;
}

// A full resync re-reads from the provider; locally it removes only the records the provider dropped.
// Garmin reads its whole history, so the athlete types the provider name before it starts.
function fullResyncConfirmation(source, providerLabel) {
  return {
    title: `${providerLabel}-Daten vollständig neu laden?`,
    message: `Alle ${providerLabel}-Daten werden erneut aus ${providerLabel} geladen. Lokale Daten bleiben erhalten; nur in ${providerLabel} gelöschte Einträge werden auch hier entfernt. ${providerLabel} wird nicht verändert.`,
    expectedText: providerLabel,
  };
}

// The server answers the start at once and reads in the background; the browser asks for the state.
const FULL_RESYNC_POLL_MS = 1000;
const FULL_RESYNC_POLL_FAILURES = 5;

async function fullResync(source) {
  if (!source) return;
  const button = $(fullResyncButtonSelector(source));
  if (!button) return;
  const providerLabel = coachProviderLabel(source);
  const confirmation = fullResyncConfirmation(source, providerLabel);
  if (!await requestConfirmation(confirmation.message, {
    title: confirmation.title,
    confirmLabel: "Neu laden",
    expectedText: confirmation.expectedText || "",
    inputLabel: "Name des Anbieters",
  })) return;
  const stateKey = `${source}Full`;
  state.localSync[stateKey] = true;
  renderFullResyncControls(source);
  try {
    const started = await api(`/api/${source}/full-resync`, { method: "POST", body: JSON.stringify({ confirm: "FULL_RESYNC" }) });
    if (started.status === "already_running") toast(`${providerLabel} läuft bereits`);
    await trackFullResync(source, started.operation_id);
  } catch (error) {
    toast(error.message, true);
    await load();
  } finally {
    settleFullResync(source);
  }
}

// A page that opens while a resync runs follows it too, so its button ends in the idle state.
function resumeFullResync(source) {
  const stateKey = `${source}Full`;
  if (!source || state.localSync[stateKey] || !state.data?.provider_resync?.[source]?.running) return;
  state.localSync[stateKey] = true;
  trackFullResync(source, null)
    .catch((error) => toast(error.message, true))
    .finally(() => settleFullResync(source));
}

// The run ended or is no longer followed: the controls follow the server's answer, not an older load.
function settleFullResync(source) {
  state.localSync[`${source}Full`] = false;
  const resync = state.data?.provider_resync?.[source];
  if (resync) resync.running = false;
  // The regular sync buttons are disabled while the flag is set; redraw them too.
  renderSettings(state.data || {});
  renderFullResyncControls(source);
}

async function trackFullResync(source, operationId) {
  const providerLabel = coachProviderLabel(source);
  const resync = await waitForFullResync(source);
  const outcome = resync.outcome && (!operationId || resync.outcome.operation_id === operationId) ? resync.outcome : null;
  if (outcome?.status === "ok") toast(`${providerLabel} vollständig neu geladen`);
  else if (outcome?.status === "partial") toast(`${providerLabel} teilweise geladen`);
  else if (["already_running", "provider_resync_running"].includes(outcome?.reason) || outcome?.status === "already_running") toast(`${providerLabel} läuft bereits`);
  else if (resync.last_error) toast(resync.last_error, true);
  else toast(`${providerLabel}: Resync nicht mehr aktiv`, true);
  await load();
}

async function waitForFullResync(source) {
  let failures = 0;
  for (;;) {
    try {
      const resync = await api(`/api/${source}/full-resync`);
      failures = 0;
      const { outcome, ...current } = resync;
      if (state.data?.provider_resync) state.data.provider_resync[source] = current;
      if (!resync.running) return resync;
      renderFullResyncControls(source);
    } catch {
      failures += 1;
      if (failures >= FULL_RESYNC_POLL_FAILURES) throw new Error("Der Resync-Status ist nicht erreichbar. Er läuft auf dem Server weiter.");
    }
    await new Promise((resolve) => setTimeout(resolve, FULL_RESYNC_POLL_MS));
  }
}

// The button's label, disabled state and pulse follow the running state.
function renderFullResyncControls() {
  renderGarminFullResync(state.data || {});
}

function renderGarminFullResync(data, garmin = data?.garmin || {}) {
  const fullResync = data?.provider_resync?.garmin || {};
  const fullRunning = Boolean(fullResync.running || state.localSync.garminFull);
  const usable = Boolean(garmin.available && garmin.configured);
  const fullButton = $("#garminFullResyncButton");
  if (fullButton) {
    renderFullResyncButton(fullButton, {
      running: fullRunning,
      blocked: !usable || Boolean(data?.garmin_sync?.running || state.localSync.garmin),
      idleLabel: "Lokale Daten neu laden",
    });
  }
  const fullStatus = $("#garminFullResyncStatus");
  if (!fullStatus || !usable) return;
  fullStatus.classList.toggle("error", Boolean(fullResync.last_error));
  let statusText = "";
  if (fullRunning && fullResync.status) statusText = fullResync.status;
  else if (fullResync.last_error) statusText = fullResync.last_error;
  else if (fullResync.last_resync_at) statusText = `Letzter vollständiger Resync: ${formatTime(fullResync.last_resync_at)}`;
  fullStatus.textContent = statusText;
  resumeFullResync(providerIds().garmin);
}

// job.error_detail is the DTO's one redacted cause (an item's detail, failed items first); items stay as the fallback.
function providerJobErrorDetail(job) {
  const details = (Array.isArray(job?.items) ? job.items : []).filter((item) => typeof item?.error_detail === "string" && item.error_detail);
  const actionable = details.find((item) => providerErrorIsNonRetryable(item.error_class)) || details.find((item) => item.status === "failed");
  return actionable?.error_detail || job?.error_detail || "";
}

async function waitForSyncJob(jobId) {
  if (!jobId) return { status: "unknown" };
  for (let attempt = 0; attempt < 180; attempt += 1) {
    const job = await api(`/api/sync/jobs/${encodeURIComponent(jobId)}`);
    // A non-retryable error (for example a missing provider configuration) will
    // not change while polling, so stop now and show the job's own message.
    if (providerErrorIsNonRetryable(job.error_class)) {
      throw new Error(providerJobErrorDetail(job) || "Die Anbindung ist nicht vollständig konfiguriert. Bitte die Verbindungseinstellungen unter Mehr prüfen.");
    }
    if (["completed", "partial", "failed"].includes(job.status)) return job;
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  throw new Error("Die Synchronisierung läuft länger als erwartet. Der Job kann unter Betrieb & Diagnose weiter verfolgt werden.");
}
