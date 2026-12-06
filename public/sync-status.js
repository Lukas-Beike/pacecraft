// The server sends a heartbeat every 15 seconds; three missed ones make the stream stale.
const STATE_EVENT_STALE_MS = 45_000;

// True while the event stream is connected and has been heard from recently, so
// Coach status changes arrive as events and need no frequent status polling.
function stateEventStreamHealthy() {
  return Boolean(state.stateEventSource && state.stateEventReady
    && Date.now() - state.stateEventActivityAt < STATE_EVENT_STALE_MS);
}

// Milliseconds until a silent stream counts as stale.
function stateEventStaleInMs() {
  return Math.max(0, state.stateEventActivityAt + STATE_EVENT_STALE_MS - Date.now());
}

function scheduleStateEventRefresh(areas) {
  (areas || []).forEach((area) => state.stateEventRefreshAreas.add(area));
  if (state.stateEventRefreshTimer) clearTimeout(state.stateEventRefreshTimer);
  state.stateEventRefreshTimer = setTimeout(() => {
    state.stateEventRefreshTimer = null;
    const requested = [...state.stateEventRefreshAreas];
    state.stateEventRefreshAreas.clear();
    // A load already in flight takes these areas as one follow-up load.
    requestBackgroundLoad("/api/bootstrap?local=1", requested).catch(() => {});
  }, 400);
}

function handleStateEvent(event) {
  if (event.lastEventId) state.stateEventLastId = Number(event.lastEventId) || state.stateEventLastId;
  let payload = {};
  try { payload = JSON.parse(event.data || "{}"); } catch (_) { return; }
  if (payload.latest_event_id !== undefined) state.stateEventLastId = Number(payload.latest_event_id) || state.stateEventLastId;
  state.stateEventActivityAt = Date.now();
  if (event.type === "ready") {
    state.stateEventReady = true;
    state.stateEventBaselined = true;
    return;
  }
  if (event.type === "heartbeat") return;
  // The first stream after the state load replays what that load already shows.
  if (!state.stateEventBaselined) return;
  if (event.type === "reset") {
    scheduleStateEventRefresh(["chat", "plan", "library", "performance", "feedback", "profile"]);
    scheduleChatStatusPoll(0);
    return;
  }
  // A submitted or finished Coach turn (possibly from another device) checks the status once.
  if (event.type === "coach" && (payload.role === "user" || payload.role === "assistant")) {
    state.chatStatusTurnEnded = payload.role === "assistant";
    scheduleChatStatusPoll(0);
  }
  const areas = {
    coach: ["chat", "profile"],
    planning: ["plan", "library"],
    provider: (() => {
      if (payload.status === "loading") return [];
      return payload.area === "performance" ? ["performance"] : ["plan", "performance"];
    })(),
    job: [],
    sync: ["plan", "performance", "library"],
  }[event.type];
  if (event.type === "sync" && !["completed", "error"].includes(payload.status)) return;
  if (areas?.length) scheduleStateEventRefresh(areas);
}

function scheduleStateEventReconnect() {
  if (state.stateEventReconnectTimer || !state.data || !navigator.onLine || document.visibilityState !== "visible") return;
  const delay = state.stateEventBackoff;
  state.stateEventBackoff = Math.min(state.stateEventBackoff * 2, 30_000);
  state.stateEventReconnectTimer = setTimeout(() => {
    state.stateEventReconnectTimer = null;
    connectStateEvents();
  }, delay);
}

function disconnectStateEvents() {
  const source = state.stateEventSource;
  state.stateEventSource = null;
  state.stateEventReady = false;
  source?.close();
  if (state.stateEventReconnectTimer) clearTimeout(state.stateEventReconnectTimer);
  state.stateEventReconnectTimer = null;
}

function connectStateEvents() {
  if (!state.data || !("EventSource" in globalThis) || state.stateEventSource || state.stateEventReconnectTimer
      || !navigator.onLine || document.visibilityState !== "visible") return;
  const source = new EventSource(`/api/state/events?since=${encodeURIComponent(state.stateEventLastId)}`, { withCredentials: true });
  state.stateEventSource = source;
  let openedAt = null;
  source.onopen = () => { if (state.stateEventSource === source) openedAt = performance.now(); };
  ["provider", "job", "planning", "coach", "sync", "reset", "ready", "heartbeat"].forEach((name) => source.addEventListener(name, handleStateEvent));
  source.onerror = () => {
    if (state.stateEventSource !== source) return;
    // Receiving headers does not prove a stable stream: a proxy or browser
    // can repeatedly disconnect immediately afterward. Preserve the backoff
    // until a connection has actually stayed open for at least 30 seconds.
    if (openedAt !== null && performance.now() - openedAt >= 30_000) state.stateEventBackoff = 1000;
    disconnectStateEvents();
    scheduleStateEventReconnect();
    // Without the stream, Coach status changes are found by the polling fallback.
    if (chatStatusPollWanted()) scheduleChatStatusPoll(0);
  };
}

function changedSyncAreas(nextVersions) {
  // A version that a load was already requested for is not requested again.
  const previous = { ...state.data?.state_versions, ...state.requestedStateVersions };
  const areaMap = {
    // Race results of past competitions come with the profile read.
    activities: ["plan", "performance", "profile"],
    // Also moved by a zone save, removal or undo: LT1/LT2 derive from the zones (#2479).
    performance: ["performance", "plan"],
    ...(providerIds().garmin ? { [providerIds().garmin]: ["performance", "plan"] } : {}),
    chat: ["chat"],
    library: ["library", "plan"],
    checkins: ["feedback", "plan"],
    activity_feedback: ["feedback", "plan", "performance"],
    // LT1 in the performance values derives from the profile's first threshold (#2427).
    profile: ["profile", "performance"],
    plan: ["plan"],
  };
  const areas = new Set();
  Object.entries(areaMap).forEach(([version, mappedAreas]) => {
    if (nextVersions?.[version] !== undefined && nextVersions[version] !== previous[version]) mappedAreas.forEach((area) => areas.add(area));
  });
  return [...areas];
}

function renderSyncStatus(status) {
  renderMaintenanceStatus(status.maintenance);
  if (!state.data) return;
  state.data.sync = {
    ...state.data.sync,
    running: Boolean(status.running),
    status: status.message || null,
    message: status.message || null,
    phase: status.phase || null,
    progress: progressPercentage(status.progress),
    last_error: status.last_error || null,
  };
  renderPerformance(state.data.performance || {}, { refreshCharts: false });
  renderSettings(state.data);
}

function renderMaintenanceStatus(maintenance) {
  updateStatusSources({
    maintenance: maintenance?.active ? {
      level: "critical",
      title: "Wartungsmodus aktiv",
      detail: "Die Datenbank wird wiederhergestellt; Änderungen sind vorübergehend pausiert.",
    } : null,
  });
}

function handleSyncStatus(status) {
  if (!status || typeof status !== "object") return;
  if (connectionsShown()) {
    void loadYazioStatus();
    // The own-workout check and clean-up advance with the Garmin refreshes (#4456).
    void loadGarminOwnWorkouts();
  }
  if (status.operation_id && status.running) {
    state.syncPoll.operationId = status.operation_id;
  }
  renderSyncStatus(status);
  const changedAreas = changedSyncAreas(status.state_versions);
  if (changedAreas.length && state.data) {
    Object.assign(state.requestedStateVersions, status.state_versions);
    requestBackgroundLoad("/api/bootstrap?local=1", changedAreas).catch(() => {});
  } else if (state.data && status.state_versions) {
    // Versions with a load still pending are recorded by that load, not here.
    const settled = Object.fromEntries(Object.entries(status.state_versions).filter(([key]) => !(key in state.requestedStateVersions)));
    state.data.state_versions = { ...state.data.state_versions, ...settled };
  }
  if (!status.running && status.operation_id && status.operation_id === state.syncPoll.operationId) {
    state.syncPoll.operationId = null;
  }
}

function scheduleSyncPoll(delay = SYNC_POLL_IDLE_MS) {
  if (state.syncPoll.timer) clearTimeout(state.syncPoll.timer);
  state.syncPoll.timer = setTimeout(() => { state.syncPoll.timer = null; void pollSyncStatus(); }, delay);
}

async function pollSyncStatus() {
  if (!state.data || document.visibilityState !== "visible" || !navigator.onLine) {
    scheduleSyncPoll(SYNC_POLL_RETRY_MS);
    return;
  }
  if (state.syncPoll.controller) return;
  const controller = new AbortController();
  state.syncPoll.controller = controller;
  try {
    const requestedAt = Date.now();
    const status = await api("/api/sync/status", { signal: controller.signal });
    handleSyncStatus(status);
    // The server answered with a valid session: entries that waited offline go out.
    void replayOutbox();
    // A body save's Garmin and Wahoo pushes keep the poll fast while it follows them (#4267).
    const followed = typeof followBodyPush === "function" && followBodyPush(status.body_push, requestedAt);
    scheduleSyncPoll(status.running || followed ? SYNC_POLL_ACTIVE_MS : SYNC_POLL_IDLE_MS);
  } catch (error) {
    if (error.name !== "AbortError") scheduleSyncPoll(SYNC_POLL_RETRY_MS);
  } finally {
    if (state.syncPoll.controller === controller) state.syncPoll.controller = null;
  }
}

function setupSyncStatusMonitoring() {
  scheduleSyncPoll(0);
}

function handleSyncVisibility() {
  if (document.visibilityState !== "visible") {
    disconnectStateEvents();
    state.syncPoll.controller?.abort();
    return;
  }
  connectStateEvents();
  scheduleSyncPoll(0);
}

function renderConnectivityStatus(online = navigator.onLine) {
  updateStatusSources({
    offline: online ? null : {
      level: "warning",
      title: "Offline",
      detail: "Eigene Einträge warten und werden später gesendet.",
      stand: true,
    },
  });
}


function setupConnectivityStatus() {
  renderConnectivityStatus();
  globalThis.addEventListener("online", () => renderConnectivityStatus(true));
  globalThis.addEventListener("offline", () => renderConnectivityStatus(false));
  globalThis.addEventListener("offline", disconnectStateEvents);
  globalThis.addEventListener("online", () => connectStateEvents());
}


const PROVIDER_FRESHNESS_STATUS = {
  fresh: "Frisch",
  partial: "Teilweise erfolgreich",
  stale: "Veraltet, aber nutzbar",
  syncing: "Wird aktualisiert",
  error: "Fehler",
  never_loaded: "Noch nie geladen",
  not_configured: "Nicht eingerichtet",
};


// Intervals.icu only receives: its states read in sending words (#3936 M-03).
const SENDING_FRESHNESS_STATUS = { fresh: "Gesendet", partial: "Teilweise gesendet", stale: "Veraltet", syncing: "Wird gesendet", never_loaded: "Noch nichts gesendet" };

const PROVIDER_FRESHNESS_ERRORS = {
  auth_required: "Erneute Anmeldung erforderlich",
  rate_limited: "Rate Limit erreicht",
  network_error: "Netzwerkfehler",
  database_busy: "Lokale Datenbank kurz ausgelastet",
  invalid_configuration: "Ungültige Konfiguration",
  provider_error: "Providerfehler",
  approval_stale: "Freigabe veraltet",
  upstream_auth: globalThis.AppApi.messageForReason("upstream_auth"),
  upstream_rate_limited: globalThis.AppApi.messageForReason("upstream_rate_limited"),
  upstream_unavailable: globalThis.AppApi.messageForReason("upstream_unavailable"),
  upstream_rejected: globalThis.AppApi.messageForReason("upstream_rejected"),
  upstream_not_found: globalThis.AppApi.messageForReason("upstream_not_found"),
};


// Pure: what the athlete reads while a provider's rate limit holds the reads, and when the app tries
// again (#4735): "Garmin bremst Abrufe gerade (zu viele Anfragen) – nächster Versuch um 15:42."
function rateLimitedLine(label, until, { timeZone, now = Date.now() } = {}) {
  const base = `${label || "Der Anbieter"} bremst Abrufe gerade (zu viele Anfragen)`;
  const when = Number.isFinite(Date.parse(until)) ? new Date(until) : null;
  if (!when) return `${base}.`;
  const sameDay = AppFormat.date(when, { timeZone }) === AppFormat.date(new Date(now), { timeZone });
  const next = sameDay ? "um " + AppFormat.time(when, { timeZone }) : AppFormat.dateTime(when, { timeZone });
  return `${base} – nächster Versuch ${next}.`;
}


// Provider ids and labels come from the bootstrap JSON, never from literals here.
function providerIds() {
  return state.data?.provider_ids || {};
}


function coachProviderLabel(provider) {
  const key = String(provider || "").trim().toLowerCase();
  return state.data?.provider_labels?.[key] || "Provider";
}


const NON_RETRYABLE_PROVIDER_ERRORS = Object.freeze(["auth_required", "invalid_configuration", "approval_stale"]);


// A busy local database is not a provider problem; the next refresh repeats the read.
const TRANSIENT_LOCAL_PROVIDER_ERRORS = Object.freeze(["database_busy"]);


function providerErrorIsNonRetryable(errorCode) {
  return NON_RETRYABLE_PROVIDER_ERRORS.includes(errorCode);
}


function providerRequiresManualAttention(entry) {
  if (!entry?.configured) return false;
  if (providerErrorIsNonRetryable(entry.error_code)) return true;
  // The athlete cannot act on a rate limit: the card names it and the next attempt (#4735).
  if (entry.error_code === "rate_limited") return false;
  if (TRANSIENT_LOCAL_PROVIDER_ERRORS.includes(entry.error_code)) return false;
  const hasFutureRetry = entry.next_retry_at && Date.parse(entry.next_retry_at) > Date.now();
  return ["error", "stale", "partial"].includes(entry.state) && !hasFutureRetry;
}


const GARMIN_KEY_RENEWAL = "in Garmin Connect Web erneuern und in der Garmin-Karte unter API-Schlüssel speichern";

function garminKeyDaysLeft(days) {
  if (days === 0) return "heute";
  return `in ${days} ${days === 1 ? "Tag" : "Tagen"}`;
}

// Pure: the Personal API key and SDK login hint for the Garmin card. A rejected
// or expired key is urgent and also raises the attention banner.
function garminKeyHint(garmin) {
  const key = garmin?.personal_api || {};
  if (!key.configured) return { text: "", urgent: false };
  const parts = [];
  const urgent = ["rejected", "expired"].includes(key.state);
  if (key.state === "rejected") parts.push(`Personal-API-Schlüssel abgelehnt – ${GARMIN_KEY_RENEWAL}`);
  else if (key.state === "expired") parts.push(`Personal-API-Schlüssel abgelaufen – ${GARMIN_KEY_RENEWAL}`);
  else if (key.state === "expiring") {
    parts.push(`Personal-API-Schlüssel läuft ${garminKeyDaysLeft(Number(key.days_left))} ab – ${GARMIN_KEY_RENEWAL}`);
  } else if (key.state === "expiry_missing") parts.push("Ablaufdatum des Personal-API-Schlüssels fehlt");
  if (garmin.sdk_skipped) parts.push("Garmin-Login für Zusatzwerte erneuern");
  return { text: parts.join(" · "), urgent };
}

// The banner names the one action that helps: a stale competition approval is sent anew (#3838).
function providerAttentionDetail(entries, labels) {
  if (entries.every((entry) => entry.error_code === "approval_stale")) return "Wettkämpfe neu senden: „Wettkämpfe senden“ in der Intervals.icu-Karte.";
  return labels.length === 1 ? `${labels[0]} benötigt manuelles Eingreifen.` : `${labels.length} Anbindungen benötigen manuelles Eingreifen.`;
}

// "Ausblenden" hides the banner on this device for 4 hours (#4736). It covers the problems shown when it was
// given: provider, error code and state; another or an additional problem shows the banner again.
const PROVIDER_ACK_KEY = "pacecraft.providerAttentionAck";
const PROVIDER_ACK_MS = 4 * 60 * 60 * 1000;

// Pure: the problem set an acknowledgement covers.
function providerAttentionSignature(entries) {
  return [...new Set(entries.map((entry) => [entry.provider, entry.error_code || "", entry.state || ""].join(":")))].sort((a, b) => a.localeCompare(b)).join("|");
}

// Pure: whether a stored acknowledgement still hides exactly these problems.
function providerAckHides(ack, signature, now = Date.now()) {
  return Boolean(ack) && ack.signature === signature && Number(ack.until) > now;
}

// Pure: whether no configured provider is failing any more, whatever its retry timing. Only then the
// acknowledgement is dropped; a scheduled retry hides the entry from the banner, not the problem.
function providerProblemsResolved(entries) {
  return Array.isArray(entries) && !entries.some((entry) => entry?.configured && ["error", "stale", "partial"].includes(entry.state));
}

function readProviderAck() {
  try { return JSON.parse(localStorage.getItem(PROVIDER_ACK_KEY) || "null"); } catch { return null; }
}

function writeProviderAck(signature) {
  try {
    if (signature) localStorage.setItem(PROVIDER_ACK_KEY, JSON.stringify({ signature, until: Date.now() + PROVIDER_ACK_MS }));
    else localStorage.removeItem(PROVIDER_ACK_KEY);
  } catch { /* Without storage the banner shows again on the next load. */ }
}

function renderProviderAttention(data) {
  const providers = (Array.isArray(data.provider_freshness) ? data.provider_freshness : [])
    .filter(providerRequiresManualAttention);
  const garminId = providerIds().garmin;
  const keyHint = garminKeyHint(data.garmin);
  // A rejected or expired key has its own, more specific line.
  const others = keyHint.urgent ? providers.filter((entry) => entry.provider !== garminId) : providers;
  const connections = { href: "#more/connections", label: "Anbindungen öffnen" };
  let provider = null;
  if (others.length) {
    const labels = [...new Set(others.map((entry) => entry.label || entry.provider || "Eine Anbindung"))];
    // Only hard failures are critical; stale or partial data is a warning.
    const hardError = others.some((entry) => entry.state === "error"
      || ["auth_required", "invalid_configuration"].includes(entry.error_code));
    const ids = [...new Set(others.map((entry) => entry.provider))];
    const signature = providerAttentionSignature(others);
    provider = providerAckHides(readProviderAck(), signature) ? null : {
      level: hardError ? "critical" : "warning",
      title: "Anbindung benötigt Aufmerksamkeit",
      detail: providerAttentionDetail(others, labels),
      action: ids.length === 1 ? { ...connections, connection: ids[0] } : connections,
      dismissLabel: "Ausblenden für 4 Stunden",
      dismiss: () => { writeProviderAck(signature); renderProviderAttention(data); },
    };
  } else if (providerProblemsResolved(data.provider_freshness)) {
    // A problem that is gone and comes back later shows normally.
    writeProviderAck(null);
  }
  updateStatusSources({
    provider,
    provider_key: keyHint.text ? {
      level: keyHint.urgent ? "critical" : "warning",
      title: "Garmin-Anbindung",
      detail: keyHint.text,
      action: { ...connections, connection: garminId },
    } : null,
  });
}


function progressPercentage(value) {
  const progress = Number(value);
  return Number.isFinite(progress) ? Math.max(0, Math.min(100, Math.round(progress))) : null;
}


function garminWindowProgress(message) {
  const match = /Zeitraum\s+(\d+)\/(\d+)/i.exec(String(message || ""));
  if (!match) return null;
  const current = Number(match[1]);
  const total = Number(match[2]);
  if (!Number.isFinite(current) || !Number.isFinite(total) || total < 1) return null;
  return Math.max(1, Math.min(99, Math.round(((current - 1) / total) * 100)));
}


function connectionProgressEntry(label, message, progress = null) {
  return { label, message: String(message || "Synchronisierung läuft…"), progress };
}


function renderConnectionsSyncProgress(data) {
  const root = $("#connectionsSyncProgress");
  if (!root) return;
  root.replaceChildren();
  const entries = [];
  const activeProviders = new Set();
  const sync = data.sync || {};
  const garminSync = data.garmin_sync || {};
  const garminRunning = Boolean(garminSync.running || state.localSync.garmin);
  if (garminRunning) {
    const message = garminSync.status || "Garmin-Synchronisierung wird gestartet…";
    entries.push(connectionProgressEntry(coachProviderLabel(providerIds().garmin), message, garminWindowProgress(message)));
    activeProviders.add(providerIds().garmin);
  }
  const resyncs = data.provider_resync || {};
  [
    [providerIds().garmin, state.localSync.garminFull],
    [providerIds().wahoo, state.localSync.wahooFull],
  ].forEach(([provider, localRunning]) => {
    const resync = resyncs[provider] || {};
    if (!resync.running && !localRunning) return;
    entries.push(connectionProgressEntry(coachProviderLabel(provider), resync.status || "Lokale Daten werden vollständig neu geladen…"));
    activeProviders.add(provider);
  });
  if (data.external_calendar?.running || state.localSync.externalCalendar) {
    entries.push(connectionProgressEntry("Gemeinsamer Kalender", data.external_calendar?.status || "Kalender wird synchronisiert…"));
    activeProviders.add("calendar");
  }
  if (data.weather?.loading || state.localSync.weather) {
    entries.push(connectionProgressEntry("Open-Meteo", "Wetter wird aktualisiert…"));
    activeProviders.add("weather");
  }
  (Array.isArray(sync.jobs) ? sync.jobs : [])
    .filter((job) => ["queued", "running"].includes(job?.status) && job.provider && !activeProviders.has(job.provider))
    .forEach((job) => {
      const completed = Number(job.progress?.completed || 0);
      const total = Number(job.progress?.total || 0);
      const progress = total > 0 ? Math.round((completed / total) * 100) : null;
      const label = coachProviderLabel(job.provider);
      let message;
      if (job.status === "queued") message = "Wartet auf den Start der Synchronisierung…";
      else if (total > 0) {
        const suffix = total === 1 ? "" : "e";
        message = `${completed}/${total} Arbeitsschritt${suffix} abgeschlossen`;
      }
      else message = "Synchronisierung läuft…";
      entries.push(connectionProgressEntry(label, message, progress));
    });
  root.hidden = !entries.length;
  entries.forEach((entry) => {
    const item = document.createElement("article");
    item.className = "connection-sync-progress-item";
    const header = document.createElement("div");
    header.className = "connection-sync-progress-header";
    const label = document.createElement("strong");
    label.textContent = entry.label;
    const message = document.createElement("span");
    message.textContent = entry.message;
    header.append(label, message);
    const bar = document.createElement("progress");
    bar.className = "connection-sync-progress-bar";
    bar.max = 100;
    if (entry.progress == null) {
      bar.classList.add("is-indeterminate");
      bar.removeAttribute("value");
      bar.setAttribute("aria-label", `${entry.label}: Fortschritt wird ermittelt`);
    } else {
      bar.value = entry.progress;
      bar.setAttribute("aria-label", `${entry.label}: ${entry.progress}%`);
    }
    item.append(header, bar);
    root.append(item);
  });
}


// Pure: one line of a card's last attempt, success and retry, without the words that say nothing
// (a retry is named only where one is due) and in "gesendet" words for the output target (#3936 M-03).
function freshnessMeta(entry, format, sends = entry.provider === providerIds().intervals) {
  const parts = [];
  if (entry.last_attempt_at) parts.push(`${sends ? "Letzter Sendeversuch" : "Letzter Versuch"}: ${format(entry.last_attempt_at)}`);
  if (entry.last_success_at) parts.push(`${sends ? "Zuletzt gesendet" : "Letzter Erfolg"}: ${format(entry.last_success_at)}`);
  else if (entry.last_attempt_at) parts.push(sends ? "Noch nichts gesendet" : "Noch kein erfolgreicher Abruf");
  if (entry.next_retry_at) parts.push(`Nächster Versuch ab: ${format(entry.next_retry_at)}`);
  else if (["error", "stale"].includes(entry.state)) parts.push("Keine automatische Wiederholung geplant");
  return parts.join(" · ");
}

// Each provider's freshness and retry entries go into its own card.
function renderProviderFreshness(data) {
  document.querySelectorAll('.connection-card [id^="freshness-"]').forEach((root) => root.replaceChildren());
  const entries = Array.isArray(data.provider_freshness) ? data.provider_freshness : [];
  entries.forEach((entry) => {
    const root = document.getElementById(`freshness-${entry.provider}`);
    if (!root) return;
    const item = document.createElement("article");
    item.className = "provider-freshness-item";
    const header = document.createElement("div");
    header.className = "provider-freshness-header";
    const title = document.createElement("strong");
    title.textContent = entry.label || entry.provider || "Provider";
    const status = document.createElement("span");
    status.className = entry.state === "fresh" || entry.state === "partial" ? "configured" : "not-configured";
    const sending = entry.provider === providerIds().intervals ? SENDING_FRESHNESS_STATUS : {};
    status.textContent = sending[entry.state] || PROVIDER_FRESHNESS_STATUS[entry.state] || "Unbekannter Status";
    header.append(title, status);
    if (entry.configured === false || entry.state === "not_configured") {
      item.append(header);
    } else {
      const meta = document.createElement("span");
      meta.className = "provider-freshness-meta";
      meta.textContent = freshnessMeta(entry, formatTime);
      item.append(header);
      if (meta.textContent) item.append(meta);
    }
    if (entry.error_code) {
      const error = document.createElement("span");
      error.className = "error";
      // The next attempt stands in the line above it, so the rate limit names only the reason (#4735).
      const limited = entry.error_code === "rate_limited" && entry.read_only;
      error.textContent = limited ? rateLimitedLine(entry.label, null) : PROVIDER_FRESHNESS_ERRORS[entry.error_code] || "Providerfehler";
      item.append(error);
    }
    if (entry.read_only && entry.configured && ["error", "stale"].includes(entry.state)) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary-button";
      button.textContent = "Erneut versuchen";
      button.disabled = providerSyncRunning(entry.provider);
      button.addEventListener("click", () => retryProvider(entry.provider, button));
      item.append(button);
    }
    if (entry.provider === providerIds().intervals && entry.area === "competitions" && entry.configured) item.append(competitionSendButton());
    root.append(item);
  });
}


function competitionSendButton() {
  const button = document.createElement("button");
  button.type = "button";
  button.id = "competitionSendButton";
  button.className = "secondary-button";
  button.disabled = state.localSync.competitions;
  button.textContent = button.disabled ? "Wird gesendet …" : "Wettkämpfe senden";
  button.addEventListener("click", () => void sendCompetitions());
  return button;
}

// Garmin and Wahoo set the local sync flag named by their provider id; the others have their own.
function providerSyncKey(provider) {
  return { weather: "weather", calendar: "externalCalendar" }[provider] || provider;
}

function providerSyncRunning(provider) {
  const key = providerSyncKey(provider);
  return Boolean(key && state.localSync[key]);
}

async function retryProvider(provider, button) {
  if (providerSyncRunning(provider)) return;
  if (button) button.disabled = true;
  try {
    if (provider === providerIds().garmin) await syncGarmin();
    else if (provider === providerIds().wahoo) await syncWahoo();
    else if (provider === "weather") await syncWeather();
    else if (provider === "calendar") await syncExternalCalendar();
  } finally {
    if (button) button.disabled = false;
  }
}
