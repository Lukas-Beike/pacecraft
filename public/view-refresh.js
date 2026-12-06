globalThis.AppViewRefresh = (() => {
  // A view refresh reads its providers before it answers; 25 s cut a 26 s Analyse refresh (#4507).
  const REFRESH_TIMEOUT_MS = 90_000;

  // The line a rate limit that held a read back is named with, or "" when none did.
  function rateLimitText(result, limitLine) {
    return result?.rate_limited_until && limitLine && result.status !== "ok" ? limitLine(result.rate_limited_until) : "";
  }

  function create({ api, waitForJob, getRoute, getRequest, getViewKey = () => null, reload, button, status, limitLine = null }) {
    let running = false;
    const isCurrent = (route, requestKey) => getRoute() === route
      && JSON.stringify({ request: getRequest(route), viewKey: getViewKey(route) }) === requestKey;

    async function showResult(result, route, request, requestKey) {
      if (!isCurrent(route, requestKey)) return;
      const outcome = result?.status;
      const limited = rateLimitText(result, limitLine);
      if (limited) return showLimit(limited, outcome === "partial", route, request, requestKey);
      if (outcome === "failed" || outcome === "error") {
        throw new Error(result.error_detail || result.message || "Aktualisierung fehlgeschlagen.");
      }
      if (["ok", "complete", "completed", "partial", "local"].includes(outcome)) {
        await reload(route, request);
        if (!isCurrent(route, requestKey)) return;
        let message = "Aktualisiert.";
        if (outcome === "partial") message = "Teilweise aktualisiert.";
        if (outcome === "local") message = "Lokale Daten aktualisiert.";
        status.textContent = message;
        return;
      }
      if (outcome === "already_running") {
        status.textContent = "Aktualisierung läuft bereits.";
        return;
      }
      throw new Error("Der Aktualisierungsstatus ist unbekannt.");
    }

    // A rate limit that held a read back is named with the next attempt, not reported as done (#4735).
    async function showLimit(text, stored, route, request, requestKey) {
      if (stored) await reload(route, request);
      if (isCurrent(route, requestKey)) status.textContent = text;
    }

    return async function refresh() {
      if (running) return;
      const route = getRoute();
      const request = getRequest(route);
      if (!request) return;
      const requestKey = JSON.stringify({ request, viewKey: getViewKey(route) });
      running = true;
      button.disabled = true;
      button.classList.add("busy");
      button.setAttribute("aria-busy", "true");
      status.textContent = "Aktualisierung läuft …";
      try {
        let result = await api(request.path, { method: "POST", body: JSON.stringify(request.body), timeoutMs: REFRESH_TIMEOUT_MS });
        const jobId = result?.id || result?.job_id || result?.job?.id;
        if (jobId) result = await waitForJob(jobId);
        await showResult(result, route, request, requestKey);
      } catch (error) {
        if (isCurrent(route, requestKey)) status.textContent = `Aktualisierung fehlgeschlagen: ${error.message}`;
      } finally {
        if (!isCurrent(route, requestKey)) status.textContent = "";
        running = false;
        button.disabled = false;
        button.classList.remove("busy");
        button.removeAttribute("aria-busy");
      }
    };
  }

  return Object.freeze({ create });
})();
