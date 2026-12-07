globalThis.AppState = (() => {
  const state = {
    data: null,
    route: null,
    initialStateLoaded: false,
    loadSequence: 0,
    loadPromise: null,
    pendingLoads: new Map(),
    loadingAreas: new Set(),
    // Server versions a background reload was requested for, until that load settles.
    requestedStateVersions: {},
    replaceDataOnLoad: false,
    // When the shown data was last loaded from the server (ms), for "Stand vor X min".
    dataStandAt: null,
    sessionGeneration: 0,
    stateEventSource: null,
    stateEventReconnectTimer: null,
    stateEventRefreshTimer: null,
    stateEventRefreshAreas: new Set(),
    stateEventLastId: 0,
    stateEventBackoff: 1000,
    // The stream announced itself ("ready") and was heard from recently.
    stateEventReady: false,
    stateEventActivityAt: 0,
    // True once a stream has caught up with the server, so a later reconnect replays real changes.
    stateEventBaselined: false,
    profileDirty: false,
    profileBaseline: null,
    planSegment: "overview",
    plannedTodayFocusPending: false,
    loadedAreas: new Set(),
    localSync: { competitions: false, garmin: false, externalCalendar: false, weather: false, garminFull: false, wahoo: false, wahooFull: false },
    syncPoll: {
      controller: null,
      timer: null,
      operationId: null,
    },
  };

  function setField(key, value) {
    if (!Object.hasOwn(state, key)) throw new Error(`Unknown state key: ${key}`);
    state[key] = value;
    return value;
  }

  function setRoute(route) {
    return setField("route", route);
  }

  function setPlanSegment(segment) {
    return setField("planSegment", segment);
  }

  return Object.freeze({ state, setRoute, setPlanSegment });
})();

const state = AppState.state;
